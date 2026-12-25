# frozen_string_literal: true

# Size, ruling and availability describe a single product option.
class Variant < ActiveRecord::Base
  belongs_to :product
end
