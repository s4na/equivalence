# frozen_string_literal: true

# Provides the default engraving policy.
class Brand < ActiveRecord::Base
  has_many :products
end
