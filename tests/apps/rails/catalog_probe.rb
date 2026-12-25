# frozen_string_literal: true

ENV['RAILS_ENV'] = 'test'
require_relative 'config/environment'

$stdout.sync = true
client = Rack::MockRequest.new(Rails.application)
while (line = $stdin.gets)
  response = client.get(JSON.parse(line))
  puts JSON.generate(['response', [response.status, JSON.parse(response.body)]])
end
