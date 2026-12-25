# frozen_string_literal: true

# Restrict every lookup to the station selected by the URL.
module StationContext
  extend ActiveSupport::Concern

  included do
    before_action :load_station
  end

  private

  def load_station
    @station = Station.find_by!(code: params[:station_id].upcase)
  end
end
