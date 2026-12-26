# frozen_string_literal: true

module Equivalence
  # Active Record dispatches these callbacks without run_callbacks.
  module DirectCallbacks
    TRANSACTION_EVENTS = %i[before_commit after_commit after_rollback].freeze

    private

    # One block entry per dispatched filter, even when an earlier filter aborts
    # the rest of the chain. A call to #callback alone may have no filters.
    def collection?(point)
      point.method_id == :callback && point.event == :b_call &&
        point.defined_class&.name == 'ActiveRecord::Associations::CollectionAssociation'
    end

    def collection(point)
      kind, chain = point.binding.local_variable_get(:method).to_s.split('_', 2)
      owner = point.self.instance_variable_get(:@owner)
      association = point.self.instance_variable_get(:@reflection).name.to_s
      append({ target: owner.class.name, chain:, kind:, association:, method: association_method(point) }.compact)
    end

    def association_method(point)
      wrapper = point.binding.local_variable_get(:callback)
      filter = wrapper.binding.local_variable_get(:callback)
      filter.to_s if filter.is_a?(Symbol)
    end

    # Rails visits all the registered callbacks at each phase and invokes
    # only the ones whose event matches. A null transaction commits immediately.
    def transaction?(point)
      return false unless point.event == :call
      return false unless TRANSACTION_EVENTS.include?(point.method_id)

      case point.defined_class&.name
      when 'ActiveRecord::ConnectionAdapters::Transaction::Callback'
        point.self.instance_variable_get(:@event) == point.method_id
      when 'ActiveRecord::Transaction'
        point.method_id == :after_commit && point.self.instance_variable_get(:@internal_transaction).nil?
      end
    end

    def transaction(point)
      block = if point.defined_class.name == 'ActiveRecord::Transaction'
                point.binding.local_variable_get(:block)
              else
                point.self.instance_variable_get(:@callback)
              end
      return @complete = false unless block

      kind, chain = point.method_id.to_s.split('_', 2)
      append(target: 'ActiveRecord::Transaction', chain:, kind:)
    end
  end

  # Observe dispatch in Rails 8 without wrapping, reordering or re-evaluating
  # filters. A condition is also a lambda, but is not the filter's own lambda.
  class CallbackTrace
    include DirectCallbacks

    FILTERS = { 'ActiveSupport::Callbacks::Filters::Before' => 'before',
                'ActiveSupport::Callbacks::Filters::After' => 'after' }.freeze

    def self.capture(sql = nil, &)
      recorder = new(sql)
      observer = TracePoint.new(:call, :return, :b_call) { |point| recorder.visit(point) }
      result = observer.enable(target_thread: Thread.current, &)
      [result, recorder.report]
    end

    def initialize(sql)
      @sql = sql
      @fiber = Fiber.current
      @chains = []
      @filters = []
      @events = []
      @complete = true
    end

    def report
      { events: @events, complete: @complete && @chains.empty? && @filters.empty? }
    end

    def visit(point)
      return foreign(point) unless @fiber.equal?(Fiber.current)

      return collection(point) if collection?(point)
      return transaction(point) if transaction?(point)

      observe(point)
    rescue StandardError
      @complete = false
    end

    private

    def foreign(point)
      @complete = false if point.method_id == :run_callbacks || collection?(point) || transaction?(point)
    end

    def observe(point)
      if point.event == :b_call
        invoke(point) if point.method_id == :make_lambda
      elsif point.method_id == :run_callbacks
        chain(point) if point.defined_class == ActiveSupport::Callbacks
      elsif @chains.last
        dispatch(point)
      end
    end

    def dispatch(point)
      case point.method_id
      when :call then filter(point, FILTERS[point.defined_class.name])
      when :expand_call_template then around(point)
      when :halted_callback_hook then halt(point) if point.event == :call
      end
    end

    def around(point)
      return unless point.event == :return && point.defined_class.name == 'ActiveSupport::Callbacks::CallbackSequence'

      record('around', point.self.instance_variable_get(:@call_template))
    end

    def chain(point)
      return @chains.pop if point.event == :return

      name = point.binding.local_variable_get(:kind).to_sym
      @chains << { target: point.self, name: name.to_s }
    end

    def filter(point, kind)
      return unless kind
      return @filters.pop if point.event == :return

      template = point.self.instance_variable_get(:@user_callback).binding.receiver
      @filters << [template, kind, @chains.last]
    end

    def invoke(point)
      return if @filters.empty?

      template, kind, frame = @filters.last
      return unless frame.equal?(@chains.last) && template.equal?(point.self)

      record(kind, template)
    end

    def halt(point)
      frame = @chains.last
      return if frame[:halted] || !point.self.equal?(frame.fetch(:target))

      frame[:halted] = true
      record('halt', nil)
    end

    def record(kind, template)
      frame = @chains.last
      entry = { target: frame[:target].class.name, chain: frame[:name], kind: }
      name = template&.instance_variable_get(:@method_name)
      entry[:method] = name.to_s if name
      append(entry)
    end

    def append(entry)
      if @events.length >= 4096
        @complete = false
        return
      end
      position(entry) if @sql
      @events << entry
    end

    def position(entry)
      entry[:after_sql] = @sql.is_a?(Proc) ? @sql.call : @sql.statements.length
      return unless @sql.respond_to?(:enqueues)

      entry[:after_jobs] = @sql.enqueues&.length
      @complete = false unless entry[:after_jobs]
    end
  end
end
