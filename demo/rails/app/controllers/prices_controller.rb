# frozen_string_literal: true

# Only the synthetic editor may publish prices or check indexing progress.
class PricesController < ApplicationController
  before_action :require_editor
  before_action :load_product, only: :update

  def index
    StoreTrace.observer&.prices
    render json: CatalogState.find(1).slice(:revision, :published)
  end

  def update
    price = read_integer('price', 100_000)
    StoreTrace.observer&.param(:price, price)
    return render json: { error: 'price' }, status: 422 unless price

    render json: CatalogState.change_price(@product, price)
  end

  private

  def require_editor
    render json: { error: 'editor' }, status: 403 unless @member.id == 5
  end
end
