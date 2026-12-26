# frozen_string_literal: true

require 'rails'
require 'action_controller/railtie'
require 'active_record'
require 'mysql2'
require_relative '../../src/equivalence/native/mysql/active_record'

# Isolated request and job handlers for comparing count updates.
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

  def self.activate(group)
    ActiveRecord::Base.with_connection do |db|
      db.transaction do
        filter = ENV['SINGLETON_IN'] == '1' ? "IN (#{group})" : "= #{group}"
        db.execute("UPDATE visits SET active = 1 WHERE group_id #{filter}")
        raise ActiveRecord::Rollback if ENV['ROLLBACK'] == '1'
      end
    end
  end

  def self.count_active(group)
    ActiveRecord::Base.with_connection do |db|
      db.select_value("SELECT COUNT(*) FROM visits WHERE group_id = #{group} AND active = 1")
    end
  end

  def self.activate_and_enqueue(group)
    activate(group)
    return { jobs: [] } if ENV['SKIP_CHECK'] == '1'

    { jobs: [{ id: SecureRandom.uuid, kind: 'count-active', args: { group: } }] }
  end

  def self.checkpoint(token, id)
    puts JSON.generate(token:, id:, checkpoint: 'read')
    ack = JSON.parse($stdin.readline)
    resume = ack.delete('token')
    raise 'unexpected resume' unless resume.present? && resume != token && ack == { 'id' => id, 'resume' => 'read' }

    resume
  end

  def self.increment(job, token)
    id = Integer(job.dig('args', 'id'))
    ActiveRecord::Base.with_connection do |db|
      raise 'missing counter' unless db.select_value("SELECT total FROM counters WHERE id = #{id}")

      token = checkpoint(token, job.fetch('id'))
      db.execute("UPDATE counters SET total = total + 1 WHERE id = #{id}")
    end
    { jobs: [], result: id, token: }
  end

  def self.perform(job, token)
    case job.fetch('kind')
    when 'increment'
      increment(job, token)
    when 'activate'
      activate_and_enqueue(Integer(job.dig('args', 'group')))
    when 'count-active'
      { jobs: [], result: count_active(Integer(job.dig('args', 'group'))) }
    else
      raise 'unknown job'
    end
  end

  # Compare visits with the requested active state.
  class CountsController < ActionController::API
    def show
      group = Integer(params.fetch(:group), 10, exception: false)
      return render json: { error: 'group' }, status: 422 unless (1..9).cover?(group)

      active = params.fetch(:active, '1')
      return render json: { error: 'active' }, status: 422 unless %w[0 1].include?(active)

      count = selected_count(group, active.to_i)
      count += 1 if ENV['OFFSET_COUNT'] == '1'
      render json: { count: }
    end

    def create
      group = Integer(params.fetch(:group), 10)
      request.env.fetch('probe.jobs') << { id: SecureRandom.uuid, kind: 'activate', args: { group: } }
      render json: { queued: true }, status: :accepted
    end

    def update
      group = Integer(params.fetch(:group), 10)
      Probe.activate(group)
      render json: { saved: true }
    end

    private

    # Run both queries to keep SQL identical when changing the response source.
    def selected_count(group, active)
      ActiveRecord::Base.with_connection do |db|
        if ENV['EXTRA_LOCK'] == '1'
          db.transaction { db.select_all("SELECT id FROM visits WHERE group_id = #{group} FOR UPDATE") }
        end
        visits = db.select_value("SELECT COUNT(*) FROM visits WHERE group_id = #{group} AND active = #{active}")
        badges = db.select_value("SELECT COUNT(*) FROM badges WHERE group_id = #{group} AND active = #{active}")
        ENV['WRONG_SOURCE'] == '1' ? badges : visits
      end
    end
  end
end

Probe::Application.initialize!
Rails.application.routes.draw do
  get '/counts/:group', to: 'probe/counts#show'
  post '/counts/:group', to: 'probe/counts#create'
  put '/counts/:group', to: 'probe/counts#update'
end

ActiveRecord::Base.establish_connection(
  adapter: 'mysql2', host: ENV.fetch('DB_HOST'), database: ENV.fetch('DB_NAME'),
  username: ENV.fetch('DB_USER'), password: File.read(ENV.fetch('DB_PASSWORD_FILE')).strip
)
$stdout.sync = true
$stdin.each_line do |line|
  spec = JSON.parse(line)
  if (job = spec['job'])
    reply, sql = Equivalence::SQLTrace.capture { Probe.perform(job, spec.fetch('token')) }
    puts JSON.generate({ token: spec.fetch('token'), id: job.fetch('id'), status: 'completed', sql: }.merge(reply))
    next
  end

  jobs = []
  session = ActionDispatch::Integration::Session.new(Rails.application)
  session.host! 'localhost'
  http, sql = Equivalence::SQLTrace.capture do
    session.process(spec.fetch('method').downcase.to_sym, spec.fetch('path'), env: { 'probe.jobs' => jobs })
    { status: session.response.status, body: JSON.parse(session.response.body) }
  end
  reply = { http:, sql: }
  reply[:jobs] = jobs if spec['method'] == 'POST'
  puts JSON.generate(reply)
end
