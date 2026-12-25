# frozen_string_literal: true

# Quantity is absolute and does not reserve stock.
class CartItem < ActiveRecord::Base
  belongs_to :member
  belongs_to :product
end
