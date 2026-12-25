# frozen_string_literal: true

# The member owns each favorite, independent of the public product fields.
class FavoritesController < ApplicationController
  before_action :load_product

  def update
    @member.favorites.insert({ product_id: @product.id })
    render json: { id: @product.id, favorite: true }
  end

  def destroy
    @member.favorites.where(product_id: @product.id).delete_all
    render json: { id: @product.id, favorite: false }
  end
end
