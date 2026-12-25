# frozen_string_literal: true

require 'rails'
require 'action_controller/railtie'
require 'active_record/railtie'
require 'mysql2'
require 'redis'

module Store
  # API-only demo. The two apps share fixtures but never share writable data.
  class Application < Rails::Application
    config.load_defaults 8.1
    config.api_only = true
    config.eager_load = true
    config.secret_key_base = SecureRandom.hex(64)
    config.logger = Logger.new($stdout)
    config.log_level = :warn

    # Each action validates the JSON body independently of query and path parameters.
    # Keep malformed JSON from becoming a framework-generated 400 first.
    ActionDispatch::Request.parameter_parsers = {}
  end
end
