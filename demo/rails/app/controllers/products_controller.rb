# frozen_string_literal: true

# Guests and members search the same public catalog.
class ProductsController < ApplicationController
  skip_before_action :load_member, unless: -> { request.has_header?('HTTP_X_MEMBER_ID') }
  before_action :prepare_search, only: :index
  before_action :load_product, only: :show

  def index
    ids, total, cache = ProductSearch.new(@query).results
    StoreTrace.observer&.catalog(ids, total, @page, @per_page)
    items = ProductCard.list(ids, @member)
    response.set_header('X-Cache', cache)
    render json: { items:, total:, page: @page, per_page: @per_page }
  end

  def show
    render json: ProductCard.details(@product, @member)
  end

  private

  def prepare_search
    params = request.query_parameters
    @page = positive_integer(params.fetch('page', '1'), 100)
    @per_page = positive_integer(params.fetch('per_page', '3'), 20)
    return render json: { error: 'pagination' }, status: 422 unless @page && @per_page

    @query = ProductQuery.new(params, @page, @per_page)
    render json: { error: 'filters' }, status: 422 unless @query.valid?
  end
end
