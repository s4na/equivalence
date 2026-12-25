# frozen_string_literal: true

ENV['RAILS_ENV'] = 'test'
require_relative 'config/environment'
client = Rack::MockRequest.new(Rails.application)

JSON.parse($stdin.read).each do |path|
  response = client.get(path)
  puts JSON.generate([response.status, JSON.parse(response.body)])
end
