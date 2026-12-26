# frozen_string_literal: true

require 'rails'
require 'action_controller/railtie'
require 'active_record'
require 'mysql2'
require_relative '../../src/equivalence/native/mysql/active_record'
require_relative '../../src/equivalence/native/rails_trace'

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

  def self.update_visits(db, group)
    filter = ENV['SINGLETON_IN'] == '1' ? 'IN (?)' : '= ?'
    active = ENV['WRONG_VALUE'] == '1' ? 0 : 1
    bind = ActiveRecord::Relation::QueryAttribute.new('group_id', group.to_s, ActiveRecord::Type::Integer.new)
    db.exec_update("UPDATE visits SET active = #{active} WHERE group_id #{filter}", 'Update', [bind])
  end

  def self.activate(group)
    early = ENV['EARLY_ENQUEUE'] == '1'
    ActiveRecord::Base.with_connection do |db|
      db.transaction do
        update_visits(db, group)
        yield if block_given? && early
        raise ActiveRecord::Rollback if ENV['ROLLBACK'] == '1'
      end
    end
    yield if block_given? && !early
  end

  def self.count_active(group)
    ActiveRecord::Base.with_connection do |db|
      db.select_value("SELECT COUNT(*) FROM visits WHERE group_id = #{group} AND active = 1")
    end
  end

  def self.activate_and_enqueue(group, trace)
    jobs = []
    activate(group) do
      next if ENV['SKIP_CHECK'] == '1'

      (ENV['DOUBLE_ENQUEUE'] == '1' ? 2 : 1).times do
        jobs << { id: SecureRandom.uuid, kind: 'count-active', args: { group: } }
        trace.enqueue(jobs.last.fetch(:id))
      end
    end
    { jobs: }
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

  # Each row commits independently so an interrupted page can be resumed.
  class Delivery < ActiveRecord::Base
    after_update_commit :confirm_activation, if: :saved_change_to_active?

    def confirm_activation
      self.class.where(id:).update_all(confirmed: 1)
    end

    def activate!
      if ENV['BYPASS_CALLBACK'] == '1'
        update_columns(active: 1)
      else
        update!(active: 1)
      end
    end

    def self.observe(group, stop, trace)
      # Use the mysql2 adapter default for paginated reads. On Linux the
      # prepared result can crash in mysql2 0.5.7 while reading its fields.
      reply, rails = Equivalence::RailsTrace.capture(trace) do
        with_connection { |db| db.unprepared_statement { activate_pending(group, stop) } }
      end
      reply.merge(rails:)
    end

    def self.activate_pending(group, stop)
      pages = []
      pending(group).find_in_batches(batch_size: 2) do |batch|
        pages << []
        batch.each do |delivery|
          delivery.activate!
          pages.last << delivery.id
          return { status: 'failed', jobs: [], result: { pages: } } if stop && pages.sum(&:length) == stop
        end
      end
      { status: 'completed', jobs: [], result: { pages: } }
    end

    def self.pending(group)
      scope = where(group_id: group)
      ENV['REPROCESS_ACTIVE'] == '1' ? scope : scope.where(active: 0)
    end

    def self.crash(spec)
      group = spec.dig('job', 'args', 'group')
      with_connection { |db| db.unprepared_statement { park_transaction(spec, group) } }
    end

    def self.park_transaction(spec, group)
      partial = activate_pending(group, spec.fetch('stop_after'))
      raise 'Expected a committed prefix' unless partial[:status] == 'failed'

      transaction do
        row = where(group_id: group, active: 0).first!
        row.activate!
        checkpoint(spec, partial[:result][:pages], row.id)
      end
    end

    def self.checkpoint(spec, pages, pending)
      puts JSON.generate(token: spec.fetch('token'), id: spec.dig('job', 'id'), pid: Process.pid,
                         checkpoint: 'before_commit', pages:, pending:)
      $stdin.gets
      raise 'Expected a forced stop'
    end
  end

  def self.perform(job, token, trace, stop)
    case job.fetch('kind')
    when 'activate-pending' then Delivery.observe(job.dig('args', 'group'), stop, trace)
    when 'increment' then increment(job, token)
    when 'activate'
      activate_and_enqueue(Integer(job.dig('args', 'group')), trace)
    when 'count-active'
      { jobs: [], result: count_active(Integer(job.dig('args', 'group'))) }
    else
      raise 'unknown job'
    end
  end

  # Compare visits with the requested active state.
  class CountsController < ActionController::API
    def visibility
      return render json: { saved: false } unless params.key?(:visible)

      value = ActiveRecord::Relation::QueryAttribute.new('visible', params[:visible], ActiveRecord::Type::Boolean.new)
      ActiveRecord::Base.with_connection do |db|
        db.exec_update('UPDATE flags SET visible = ? WHERE id = 1', 'Update', [value])
      end
      render json: { saved: true }
    end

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
      unless (1..9).cover?(group)
        enqueue('count-active', group) if ENV['ENQUEUE_ON_REJECTION'] == '1'
        return render json: { error: 'group' }, status: 422
      end

      enqueue('activate', group)
      render json: { queued: true }, status: :accepted
    end

    def update
      group = Integer(params.fetch(:group), 10)
      Probe.activate(group)
      render json: { saved: true }
    end

    private

    def enqueue(kind, group)
      job = { id: SecureRandom.uuid, kind:, args: { group: } }
      request.env.fetch('probe.jobs') << job
      request.env.fetch('probe.trace').enqueue(job.fetch(:id))
    end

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
  put '/visibility', to: 'probe/counts#visibility'
  get '/counts/:group', to: 'probe/counts#show'
  post '/counts/:group', to: 'probe/counts#create'
  put '/counts/:group', to: 'probe/counts#update'
end

ActiveRecord::Base.establish_connection(
  adapter: 'mysql2', prepared_statements: true, host: ENV.fetch('DB_HOST'), database: ENV.fetch('DB_NAME'),
  port: Integer(ENV.fetch('DB_PORT', '3306')),
  username: ENV.fetch('DB_USER'), password: File.read(ENV.fetch('DB_PASSWORD_FILE')).strip
)
$stdout.sync = true
$stdin.each_line do |line|
  spec = JSON.parse(line)
  if (job = spec['job'])
    Probe::Delivery.crash(spec) if spec['crash'] && job['kind'] == 'activate-pending'
    token = spec.fetch('token')
    reply, sql, enqueues = Equivalence::SQLTrace.capture(enqueues: true) do |trace|
      Probe.perform(job, token, trace, spec['stop_after'])
    end
    puts JSON.generate({ token:, id: job.fetch('id'), status: 'completed', sql:, enqueues: }.merge(reply))
    next
  end

  jobs = []
  session = ActionDispatch::Integration::Session.new(Rails.application)
  session.host! 'localhost'
  http, sql, enqueues = Equivalence::SQLTrace.capture(enqueues: true) do |trace|
    env = { 'probe.jobs' => jobs, 'probe.trace' => trace }
    session.process(spec.fetch('method').downcase.to_sym, spec.fetch('path'), env:)
    { status: session.response.status, body: JSON.parse(session.response.body) }
  end
  reply = { http:, sql:, enqueues: }
  reply[:jobs] = jobs if spec['method'] == 'POST'
  puts JSON.generate(reply)
end
