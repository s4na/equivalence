# frozen_string_literal: true

# Reviews belong to the shared catalog fixtures.
class Review < ActiveRecord::Base
  belongs_to :product
end
