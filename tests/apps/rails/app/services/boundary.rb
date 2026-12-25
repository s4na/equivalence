# frozen_string_literal: true

# The integration runner executes each storage request and returns its result.
module Boundary
  module_function

  def call(name, operation, *parents)
    puts JSON.generate([name, operation, parents])
    JSON.parse($stdin.readline)
  end
end
