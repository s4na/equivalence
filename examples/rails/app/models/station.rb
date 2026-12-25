# frozen_string_literal: true

# Group measurements by the station that recorded them.
class Station < ActiveRecord::Base
  has_many :readings
end
