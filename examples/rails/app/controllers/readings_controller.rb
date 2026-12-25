# frozen_string_literal: true

# Expose a filtered collection and the measured values of one reading.
class ReadingsController < ActionController::API
  include StationContext

  before_action :load_reading, only: %i[show update]

  def index
    @readings = @station.readings.in_band(params.fetch(:band, 'uv').downcase).order(:measured_at)
  end

  def show; end

  def update
    @reading.update!(reading_params)
    render :show
  end

  private

  def load_reading
    @reading = @station.readings.find(params[:id])
  end

  def reading_params
    params.expect(reading: %i[value units])
  end
end
