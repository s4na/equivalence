# frozen_string_literal: true

require 'json'
require_relative 'offline_prism'

# Identify anonymous block arguments by byte location in the original Ruby.
# Ignore ampersands in parameters, operators, comments and string literals.
def forwarded_blocks(source)
  result = Prism.parse(source)
  return [] unless result.success?

  positions = []
  pending = [result.value]
  until pending.empty?
    node = pending.pop
    positions << node.location.start_offset if node.is_a?(Prism::BlockArgumentNode) && !node.expression
    pending.concat(node.compact_child_nodes)
  end
  positions.sort
end

JSON.parse($stdin.read).each { |source| puts JSON.generate(forwarded_blocks(source)) }
