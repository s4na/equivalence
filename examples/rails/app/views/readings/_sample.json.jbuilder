# frozen_string_literal: true

json.extract! sample, :id, :channel
json.measurement do
  json.amount sample.value
  json.unit sample.units
end
