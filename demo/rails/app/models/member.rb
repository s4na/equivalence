# frozen_string_literal: true

# A synthetic identity selected by the caller, without a login flow.
class Member < ActiveRecord::Base
  has_many :favorites
  has_many :cart_items

  def cart
    rows = cart_items.joins(:product).order(:product_id).pluck(:product_id, :quantity, 'products.price')
    StoreTrace.observer&.cart(rows)
    items = rows.map do |id, quantity, price|
      { id:, quantity:, unit_price: price, line_total: quantity * price }
    end
    { items:, subtotal: items.sum { |item| item[:line_total] } }
  end
end
