# frozen_string_literal: true

# Parse only the supplied strings. Never load files from the application.
require 'json'

begin
  require 'prism'
rescue LoadError => e
  raise unless e.path == 'prism'

  # Ruby 4.1 ships Prism as a bundled gem. Keep the offline parser on the
  # interpreter's gem path, independent of the inspected application's bundle.
  require 'rubygems'
  Gem.use_paths(Gem.default_dir, [Gem.default_dir])
  require 'prism'
end

# Inventory explicit response status arguments in controller instance methods.
module Statuses
  RESPONSES = %i[render head redirect_to redirect_back redirect_back_or_to].freeze
  SCOPES = [Prism::DefNode, Prism::ClassNode, Prism::ModuleNode, Prism::SingletonClassNode, Prism::LambdaNode].freeze

  module_function

  def walk(root)
    pending = [root].compact
    until pending.empty?
      node = pending.pop
      yield node
      pending.concat(node.compact_child_nodes.reverse) unless SCOPES.any? { |scope| node.is_a?(scope) }
    end
  end

  # Prism shipped with Ruby 3.3 called all three alternative arms consequent.
  def alternative(node)
    return node.subsequent if node.respond_to?(:subsequent)
    return node.else_clause if node.respond_to?(:else_clause)

    node.consequent
  end

  # Visit only the values of conditional branches. Predicates and case
  # patterns do not supply the status. Keep an unknown arm as nil.
  def branches(node)
    case node
    when Prism::IfNode, Prism::UnlessNode then [node.statements, alternative(node)]
    when Prism::CaseNode then [*node.conditions.map(&:statements), alternative(node)]
    when Prism::ElseNode then [node.statements]
    when Prism::StatementsNode then [node.body.last]
    end
  end

  def status_code(value)
    value.to_s if (100..599).cover?(value)
  end

  def values(node)
    case node
    when Prism::ParenthesesNode then values(node.body)
    when Prism::SymbolNode then [node.unescaped]
    when Prism::IntegerNode then [status_code(node.value)]
    else branches(node)&.flat_map { |arm| values(arm) } || [nil]
    end
  end

  def options(hash)
    statuses = hash.elements.filter_map do |entry|
      return [nil] unless entry.is_a?(Prism::AssocNode) && entry.key.is_a?(Prism::SymbolNode)

      entry.value if entry.key.unescaped == 'status'
    end
    return [] if statuses.empty?

    statuses.one? ? values(statuses.first) : [nil]
  end

  def arguments(call)
    args = call.arguments&.arguments || []
    return values(args.first) if call.name == :head

    case args.last
    when Prism::KeywordHashNode, Prism::HashNode then options(args.last)
    else []
    end
  end

  def response?(node)
    node.is_a?(Prism::CallNode) && RESPONSES.include?(node.name) &&
      (node.receiver.nil? || node.receiver.is_a?(Prism::SelfNode))
  end

  def calls(method)
    found = []
    walk(method.body) do |node|
      next unless response?(node)

      arguments(node).uniq.each do |status|
        found << { method: node.name, status: status, line: node.location.start_line }
      end
    end
    found
  end

  def action(node)
    { action: node.name, line: node.location.start_line, calls: calls(node) }
  end

  # Prism distinguishes implicit calls from local variable reads even
  # when both are bare identifiers in the general-purpose syntax tree.
  def implicit_calls(node)
    sites = []
    walk(node.body) do |call|
      next unless call.is_a?(Prism::CallNode) && call.variable_call?

      sites << { method: call.name, line: call.location.start_line }
    end
    { line: node.location.start_line, column: node.location.start_column, calls: sites }
  end

  def jobs(body)
    entries = []
    walk(body) do |node|
      case node
      when Prism::ClassNode, Prism::ModuleNode then entries.concat(jobs(node.body))
      when Prism::DefNode then entries << implicit_calls(node) if node.name == :perform && !node.receiver
      end
    end
    entries
  end

  def actions(body, controller: false)
    entries = []
    walk(body) do |node|
      case node
      when Prism::ClassNode then entries.concat(actions(node.body, controller: node.name.to_s.end_with?('Controller')))
      when Prism::ModuleNode then entries.concat(actions(node.body))
      when Prism::DefNode then entries << action(node) if controller && !node.receiver
      end
    end
    entries
  end
end

JSON.parse($stdin.read).each do |file, source|
  result = Prism.parse(source)
  scanner = file.start_with?('app/jobs/') ? :jobs : :actions
  puts JSON.generate([file, result.success? ? Statuses.public_send(scanner, result.value) : nil])
end
