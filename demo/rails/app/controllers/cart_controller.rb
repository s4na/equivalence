# frozen_string_literal: true

# Cart writes return the full ordered cart for the selected member.
class CartController < ApplicationController
  before_action :load_product, only: %i[update destroy]

  def show
    render json: @member.cart
  end

  def update
    quantity = read_integer('quantity', 99)
    StoreTrace.observer&.param(:quantity, quantity)
    return render json: { error: 'quantity' }, status: 422 unless quantity

    StoreTrace.observer&.step('stock', @product.stock)
    return render json: { error: 'stock' }, status: 409 if quantity > @product.stock

    @member.cart_items.upsert({ product_id: @product.id, quantity: }, update_only: [:quantity])
    show
  end

  def destroy
    @member.cart_items.where(product_id: @product.id).delete_all
    show
  end

  def quote
    coupon = request.query_parameters.fetch('coupon', '')
    StoreTrace.observer&.param(:coupon, coupon)
    return render json: { error: 'coupon' }, status: 422 unless ['', 'SAVE10'].include?(coupon)

    render json: Quote.calculate(@member.cart[:subtotal], @member.tier, coupon)
  end
end
