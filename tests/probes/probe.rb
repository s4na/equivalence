# frozen_string_literal: true

require 'rails'
require 'action_controller/railtie'
require 'active_record'
require 'mysql2'
require_relative '../../src/equivalence/native/mysql/active_record'

module Probe
  # Boot an API with its own routes, without a web server.
  class Application < Rails::Application
    config.load_defaults 8.1
    config.root = __dir__
    config.api_only = true
    config.eager_load = false
    config.secret_key_base = SecureRandom.hex(64)
    config.logger = Logger.new(nil)
  end

  # Both reads are always executed. Only the returned count can differ.
  class CountsController < ActionController::API
    def show
      group = Integer(params.fetch(:group), 10)
      count = ActiveRecord::Base.with_connection do |db|
        if ENV['EXTRA_LOCK'] == '1'
          db.transaction { db.select_all("SELECT id FROM visits WHERE group_id = #{group} FOR UPDATE") }
        end
        visits = db.select_value("SELECT COUNT(*) FROM visits WHERE group_id = #{group} AND active = 1")
        badges = db.select_value("SELECT COUNT(*) FROM badges WHERE group_id = #{group} AND active = 1")
        ENV['WRONG_SOURCE'] == '1' ? badges : visits
      end
      render json: { count: }
    end

    def update
      group = Integer(params.fetch(:group), 10)
      ActiveRecord::Base.with_connection do |db|
        db.transaction do
          db.execute("UPDATE visits SET active = 1 WHERE group_id = #{group}")
          raise ActiveRecord::Rollback if ENV['ROLLBACK'] == '1'
        end
      end
      render json: { saved: true }
    end
  end
end

Probe::Application.initialize!
Rails.application.routes.draw do
  get '/counts/:group', to: 'probe/counts#show'
  put '/counts/:group', to: 'probe/counts#update'
end

ActiveRecord::Base.establish_connection(
  adapter: 'mysql2', host: ENV.fetch('DB_HOST'), database: ENV.fetch('DB_NAME'),
  username: ENV.fetch('DB_USER'), password: File.read(ENV.fetch('DB_PASSWORD_FILE')).strip
)
$stdout.sync = true
$stdin.each_line do |line|
  spec = JSON.parse(line)
  session = ActionDispatch::Integration::Session.new(Rails.application)
  session.host! 'localhost'
  http, sql = Equivalence::SQLTrace.capture do
    session.process(spec.fetch('method').downcase.to_sym, spec.fetch('path'))
    { status: session.response.status, body: JSON.parse(session.response.body) }
  end
  puts JSON.generate({ http:, sql: })
end
