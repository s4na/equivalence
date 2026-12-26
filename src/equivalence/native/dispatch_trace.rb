# frozen_string_literal: true

require_relative 'dispatch_sites'

module Equivalence
  # Some Ruby versions optimize send and __send__ away. In that case require
  # the actual call to match the selected receiver and name at the same site.
  module DispatchSelection
    private

    def operand(point, expression)
      case expression
      when Prism::SelfNode then point.self
      when Prism::LocalVariableReadNode then point.binding.local_variable_get(expression.name)
      when Prism::InstanceVariableReadNode
        Kernel.instance_method(:instance_variable_get).bind_call(point.self, expression.name)
      when Prism::StringNode, Prism::SymbolNode then expression.unescaped
      end
    end

    def select_send(point, site, node)
      receiver = node.receiver ? operand(point, node.receiver) : point.self
      name = operand(point, node.arguments&.arguments&.first)
      return gap('unresolved_send') unless [String, Symbol].include?(object_class(name))

      value = object_class(name) == String ? String.new(name) : name.to_s
      @pending = [site, receiver, value]
    end

    def forwarding(point, path)
      site, node = site_at(path, point.lineno)
      return unless site && site[:signal] == 'public_send'
      return gap('overridden_dispatch') unless point.method_id == :public_send && Kernel.equal?(point.defined_class)

      @pending = [site, point.self, literal_selector(node)]
    end

    def literal_selector(node)
      argument = node.arguments&.arguments&.first
      argument.unescaped if argument.is_a?(Prism::SymbolNode) || argument.is_a?(Prism::StringNode)
    end

    def object_class(value)
      Kernel.instance_method(:class).bind_call(value)
    end

    def module_name(value)
      Module.instance_method(:name).bind_call(value) if Kernel.instance_method(:is_a?).bind_call(value, Module)
    end

    def receiver_name(value)
      if Kernel.instance_method(:is_a?).bind_call(value, Module)
        name = module_name(value)
        "#{name}.singleton_class" if name
      else
        module_name(object_class(value))
      end
    end

    def target(point)
      site, receiver, name = @pending
      @pending = nil
      return gap('missing_target') unless %i[call c_call].include?(point.event)
      return gap('receiver_changed') unless BasicObject.instance_method(:equal?).bind_call(receiver, point.self)
      return gap('target_changed') unless selected?(name, point)

      record(site, receiver, point.callee_id.to_s, owner_label(point))
    end

    def selected?(name, point)
      return missing?(name, point) if point.method_id == :method_missing
      # public_send may invoke a conversion on the receiver before dispatch.
      return false if point.method_id == :to_str && name != 'to_str'

      !name || name == point.callee_id.to_s
    end

    def missing?(name, point)
      return false unless point.event == :call
      return true if !name || name == 'method_missing'

      kind, key = point.parameters.first
      return false unless kind == :req && key

      actual = point.binding.local_variable_get(key)
      object_class(actual) == Symbol && actual.to_s == name
    end

    def owner_label(point)
      owner = point.defined_class
      return if BasicObject.instance_method(:equal?).bind_call(owner, object_class(point.self))
      return module_name(owner) || :unnamed unless Module.instance_method(:singleton_class?).bind_call(owner)

      # A class method can be attributed to a named class, even if inherited.
      # An individual object's singleton class has no stable public label.
      attached = Class.instance_method(:attached_object).bind_call(owner)
      name = module_name(attached)
      return :unnamed unless name
      return if BasicObject.instance_method(:equal?).bind_call(attached, point.self)

      "#{name}.singleton_class"
    end
  end

  # A Ruby implementation enters at its definition, so use the caller frame
  # to distinguish a direct call from the same selector inside a library.
  module DispatchLookup
    BUILTINS = %i[public_send const_get].freeze

    def lookup?(point)
      case point.event
      when :call
        BUILTINS.include?(point.callee_id) || (point.method_id == :method_missing && !@pending)
      when :return
        %i[constantize safe_constantize].include?(point.callee_id)
      end
    end

    private

    def check_lookup(point, location)
      path = location.absolute_path || location.path
      return constant(point, path, location.lineno) if point.event == :return

      site, = site_at(path, location.lineno)
      gap('overridden_dispatch') if site && overridden?(site[:signal], point)
    end

    def overridden?(signal, point)
      BUILTINS.include?(signal.to_sym) && (signal == point.callee_id.to_s || point.method_id == :method_missing)
    end

    def constant(point, path, line)
      site, = site_at(path, line)
      return unless site && site[:signal] == point.callee_id.to_s

      record(site, point.self, module_name(point.return_value))
    end
  end

  # A target is the method actually entered, or the named module returned
  # by a constant lookup. Never evaluate the expression or invoke it again.
  class DispatchTrace
    include DispatchSelection
    include DispatchLookup

    def self.capture(root: nil, &)
      root ||= Rails.root if defined?(Rails) && Rails.respond_to?(:root)
      recorder = new(root || Dir.pwd)
      trace = TracePoint.new(:line, :call, :return, :b_call, :c_call, :c_return) do |event|
        path = DispatchSites.source(event.path)
        location = caller_locations(2, 1).first if recorder.lookup?(event)
        recorder.observe(event, path, location)
      end
      # A block without an explicit target can trace only the current thread.
      # Watch every thread for gaps, but attribute calls only to the owner.
      result = trace.enable(target_thread: nil, &)
      [result, recorder.report]
    end

    def initialize(root)
      @sites = DispatchSites.new(root)
      @thread = Thread.current
      @fiber = Fiber.current
      @events = []
      @gaps = {}
    end

    def report
      gap('missing_target') if @pending
      { complete: @gaps.empty?, events: @events, gaps: @gaps.keys.sort }
    end

    def observe(point, path, location)
      return foreign(point, path, location) unless @fiber.equal?(Fiber.current)

      target(point) if @pending
      generated_block(point) if @generated
      check_lookup(point, location) if location
      visit(point, path)
    rescue StandardError
      gap('unreadable_dispatch')
    end

    private

    def foreign(point, path, location)
      return unless @sites.at(path, point.lineno) ||
                    (location && @sites.at(location.absolute_path || location.path, location.lineno))

      gap(@thread.equal?(Thread.current) ? 'cross_fiber' : 'cross_thread')
    end

    def visit(point, path)
      case point.event
      when :line then executed(point, path)
      when :call then generated(point, path)
      when :c_call then forwarding(point, path) if point.callee_id == :public_send
      when :c_return then constant(point, path, point.lineno) if point.callee_id == :const_get
      end
    end

    def site_at(path, line)
      found = @sites.at(path, line)
      return gap(found.to_s) if found.is_a?(Symbol)

      found
    end

    def executed(point, path)
      site, node = site_at(path, point.lineno)
      return unless site

      case site[:signal]
      when 'send', '__send__' then select_send(point, site, node)
      when 'eval', 'instance_eval', 'class_eval', 'module_eval' then gap('unresolved_eval')
      end
    end

    def generated(point, path)
      site, node = site_at(path, point.lineno)
      return unless site

      if site[:signal] == 'method_missing' && point.method_id == :method_missing
        record(site, point.self, 'method_missing', owner_label(point))
      elsif %w[define_method define_singleton_method].include?(site[:signal]) && node.block
        @generated = [site, point.callee_id, point.self, owner_label(point)]
      end
    end

    # A real define_method dispatch enters its block immediately after :call.
    # A surrounding method merely declaring a block on this line does not.
    def generated_block(point)
      site, name, receiver, owner = @generated
      @generated = nil
      return unless point.event == :b_call && point.callee_id == name && point.lineno == site[:line]

      record(site, receiver, name.to_s, owner)
    end

    def record(site, receiver, target, owner = nil)
      return gap('unnamed_owner') if owner == :unnamed
      return gap('event_limit') if @events.size >= 4096

      name = receiver_name(receiver)
      return gap('unnamed_target') if target.to_s.empty? || name.to_s.empty?

      @events << site.merge(receiver: owner ? "#{name} (#{owner})" : name, target:)
    end

    def gap(code)
      @gaps[code] = true
      nil
    end
  end
end
