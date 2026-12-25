# frozen_string_literal: true

require 'rails'
require 'action_controller/railtie'

module ParcelDemo
  # Boot only the Rails components needed for request dispatch.
  class Application < Rails::Application
    config.load_defaults 8.0
    config.root = File.expand_path('..', __dir__)
    config.eager_load = false
    config.api_only = true
    config.logger = Logger.new(nil)
    config.hosts.clear
    config.secret_key_base = SecureRandom.hex(64)
  end
end
