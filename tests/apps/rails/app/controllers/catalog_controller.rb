# frozen_string_literal: true

# Render a filtered selection or a client error.
class CatalogController < ActionController::API
  def index
    color = params[:color]
    Boundary.call('application', { color: color }, 'request')
    return render json: { error: 'color' }, status: 422 unless color.match?(/\A[a-z]+\z/)

    render json: { titles: Catalog.new(color).fetch }
  end
end
