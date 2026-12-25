# frozen_string_literal: true

# Represent one measurement on a named channel.
class Reading < ActiveRecord::Base
  belongs_to :station
  scope :in_band, ->(key) { where(channel: key) }
end
