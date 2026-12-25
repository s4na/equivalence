# frozen_string_literal: true

# The member owns each favorite, independent of the public product fields.
class FavoritesController < ApplicationController
  before_action :load_product

  def update
    @member.favorites.insert({ product_id: @product.id })
    render_favorite(true)
  end

  def destroy
    @member.favorites.where(product_id: @product.id).delete_all
    render_favorite(false)
  end

  private

  def render_favorite(favorite)
    StoreTrace.observer&.favorite
    render json: { id: @product.id, favorite: }
  end
end
