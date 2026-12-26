# frozen_string_literal: true

# Dedicated Redis on loopback only. The poller acts on the entire schedule set.
abort 'Expected isolated Redis' unless ENV.fetch('REDIS_URL').match?(%r{\Aredis://127\.0\.0\.1:\d+/0\z})

ENV['RAILS_ENV'] = 'test'
ENV['DATABASE_URL'] = 'sqlite3::memory:'
ENV.delete('EQUIV_SQL_EVENTS')

require 'rails'
require 'active_record/railtie'
require 'active_job/railtie'
require 'active_support/testing/time_helpers'
require 'sidekiq/api'
require 'sidekiq/scheduled'
require 'active_job/queue_adapters/sidekiq_adapter'
require 'solid_queue'
require_relative '../../src/equivalence/native/mysql/active_record'
require_relative '../../src/equivalence/native/queue_trace'
require_relative '../../src/equivalence/native/queue_worker'
require_relative '../../src/equivalence/native/callback_trace'

# Exercise Active Job under Rails transaction callbacks.
class QueueChecks < Rails::Application
  config.load_defaults 8.1
  config.root = __dir__
  config.eager_load = false
  config.secret_key_base = SecureRandom.hex(64)
  config.logger = Logger.new(nil)

  def self.dispatch_due(adapter)
    if adapter == :solid_queue
      SolidQueue::ScheduledExecution.dispatch_next_batch(10)
    else
      Sidekiq::Scheduled::Enq.new(Sidekiq.default_configuration).enqueue_jobs(['schedule'])
    end
  end

  # Adapter incompatibility must fail before the destructive fetch.
  def self.verify_missing_wrapper(job)
    adapter = ActiveJob::QueueAdapters::SidekiqAdapter
    wrapper = adapter.send(:remove_const, :JobWrapper)
    Equivalence::QueueWorker.perform(job)
    raise 'Consumed work without a wrapper'
  rescue NameError => e
    raise unless e.name == :JobWrapper
    raise 'Lost the job' unless Sidekiq::Queue.new(DeliverJob::QUEUE).map(&:jid) == [job[:id]]
  ensure
    adapter.const_set(:JobWrapper, wrapper) if wrapper
  end

  # An outer transaction might enqueue only after the observation has ended.
  def self.verify_incomplete_capture
    previous = ActiveJob::Base.queue_adapter
    ActiveRecord::Base.transaction do
      _, jobs = Equivalence::QueueTrace.capture { DeliverJob.perform_later(1) }
      raise 'Deferred work reported as an empty queue' unless jobs.nil?
      raise 'Queue adapter not restored' unless ActiveJob::Base.queue_adapter.equal?(previous)

      raise ActiveRecord::Rollback
    end
  end
end

Rails.application.initialize!
require_relative 'deliver_job'
abort 'Expected ephemeral SQLite' unless ActiveRecord::Base.connection_db_config.database == ':memory:'

ActiveRecord::Schema.verbose = false
load File.join(Gem.loaded_specs.fetch('solid_queue').full_gem_path,
               'lib/generators/solid_queue/install/templates/db/queue_schema.rb')

Sidekiq.configure_client do |config|
  config.redis = { url: ENV.fetch('REDIS_URL') }
  config.logger = Logger.new(nil)
end
abort 'Expected an empty schedule' if Sidekiq::ScheduledSet.new.size.positive?
