# frozen_string_literal: true

# Render quote totals and eligibility as JSON.
class QuotesController < ActionController::API
  def show
    count = params[:units].to_i
    if Parcel.allowed?(count)
      render json: { total: Parcel.cost(count) }
    else
      render json: { error: 'units' }, status: 422
    end
  end

  def availability
    render json: { allowed: Parcel.allowed?(params[:units].to_i) }
  end
end
