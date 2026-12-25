# frozen_string_literal: true

# Change only this command's copy of the application. Send requests through
# the same Rails integration session and clients as the normal capture.
require_relative 'trace'

def variation(target, input, &)
  patch = Module.new(&)
  target.prepend(patch)
  $stdout.puts JSON.generate(capture(input))
ensure
  patch.remove_method(*patch.instance_methods(false), *patch.private_instance_methods(false))
end

$stdout.sync = true
inputs = $stdin.each_line.lazy.map { |line| JSON.parse(line) }

# The analyzer matches both forms, but the application has folded the input.
variation(ProductQuery, inputs.next) do
  def normalize(value)
    super&.downcase
  end
end

# With a single word the operator doesn't change which items match.
variation(ProductQuery, inputs.next) do
  def body
    super.tap { |data| data.dig(:query, :bool, :must, :match, :name)[:operator] = 'or' }
  end
end

# Only two other products share this category.
variation(Product, inputs.next) do
  def related_ids
    Product.where(category:).where.not(id:).order(:id).limit(3).pluck(:id)
  end
end

# Both sources are false for this example. The in-memory override isn't saved.
variation(Product, inputs.next) do
  def engraving_source
    self.engraving = false
    self
  end
end

# Control: reordering conjuncts within a single nested query is harmless.
variation(ProductQuery, inputs.next) do
  def variant_filters
    super.reverse
  end
end

# Changing the order of two SQL predicates leaves the result unchanged.
variation(Product, inputs.next) do
  def related_ids
    Product.where.not(id:).where(category:).order(:id).limit(2).pluck(:id)
  end
end
