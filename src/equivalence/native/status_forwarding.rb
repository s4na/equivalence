# frozen_string_literal: true

# Extend the response scanner with one-hop calls on the same controller.
# Keep the original unknown value at the helper's own response site.
module StatusForwarding
  NON_POSITIONAL = %i[keyword_hash_node splat_node forwarding_arguments_node].freeze

  def calls(method, helpers)
    found = direct_calls(method)
    return found if helpers.empty?

    walk(method.body, blocks: false) do |node|
      next unless local_helper?(node, helpers)

      arg = positional(node)
      found.concat(candidates(node, helpers.fetch(node.name), arg)) if arg
    end
    found.sort_by { |call| call[:line] }
  end

  def helpers_in(body, excluded)
    return {} unless body.is_a?(Prism::StatementsNode)

    definitions = definition_counts(body)
    body.body.grep(Prism::DefNode).each_with_object({}) do |method, helpers|
      next if method.receiver || excluded.include?(method.name) || definitions[method.name] != 1

      response = forwarded_response(method)
      helpers[method.name] = response if response
    end
  end

  private

  # A second definition under a condition can hide a direct declaration.
  def definition_counts(body)
    counts = Hash.new(0)
    walk(body) do |node|
      counts[node.name] += 1 if node.is_a?(Prism::DefNode) && !node.receiver
    end
    counts
  end

  def stable?(body, name)
    walk(body) do |node|
      return false if node.is_a?(Prism::LambdaNode)
      return false if node.is_a?(Prism::CallNode) && %i[binding eval local_variable_set].include?(node.name)
      next unless node.type.to_s.start_with?('local_variable_') && node.name == name

      return false unless node.is_a?(Prism::LocalVariableReadNode)
    end
    true
  end

  def required_parameter(method)
    params = method.parameters&.compact_child_nodes
    params.first.name if params&.one? && params.first.is_a?(Prism::RequiredParameterNode)
  end

  def forwarded_response(method)
    name = required_parameter(method)
    return unless name && method.body.is_a?(Prism::StatementsNode)

    response = method.body.body.last
    return unless response?(response)

    value = arguments(response).first
    return unless value.is_a?(Prism::LocalVariableReadNode) && value.name == name

    response if stable?(method.body, name)
  end

  def local_helper?(node, helpers)
    node.is_a?(Prism::CallNode) && helpers.key?(node.name) &&
      (node.receiver.nil? || node.receiver.is_a?(Prism::SelfNode))
  end

  def positional(node)
    args = node.arguments&.arguments
    return unless args&.one? && !node.block
    return if NON_POSITIONAL.include?(args.first.type)

    args.first
  end

  def candidates(node, response, arg)
    values(arg).uniq.map do |status|
      { method: response.name, status: status, line: node.location.start_line,
        via: node.name, response_line: response.location.start_line }
    end
  end
end
