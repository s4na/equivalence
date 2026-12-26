# frozen_string_literal: true

require 'delegate'
require 'time'

module Equivalence
  # One synchronous Active Job producer in a disposable test process.
  # Capture at the adapter boundary, before after_enqueue can change the job.
  # Consumers must wait until capture completes. A nil list means unknown.
  class QueueTrace < SimpleDelegator
    ENQUEUE = /\Aenqueue(?:_at|_all)?\.active_job\z/
    SIDEKIQ = 'ActiveJob::QueueAdapters::SidekiqAdapter'
    SOLID_QUEUE = 'ActiveJob::QueueAdapters::SolidQueueAdapter'

    def self.capture(trace = nil, &)
      base = ActiveJob::Base
      adapter = base.queue_adapter
      wrapper = new(adapter, trace)
      base.queue_adapter = wrapper
      begin
        result = ActiveSupport::Notifications.subscribed(wrapper.method(:check), ENQUEUE, &)
        [result, wrapper.jobs]
      ensure
        base.queue_adapter = adapter
      end
    end

    def initialize(adapter, trace)
      super(adapter)
      @trace = trace
      @owner = Thread.current
      @jobs = []
      @adapter_name = ActiveJob.adapter_name(adapter)
      @provider = adapter.class.name
      invalidate if transaction_open?
    end

    def queue_adapter_name
      @adapter_name
    end

    def check(event)
      # Bulk calls need a per-acceptance identity and order the bulk API lacks.
      invalidate unless event.payload[:adapter].equal?(self) && event.name != 'enqueue_all.active_job'
    end

    def jobs
      invalidate if transaction_open?
      @jobs unless @incomplete
    end

    def enqueue(job)
      accept(job, nil) { __getobj__.enqueue(job) }
    end

    def enqueue_at(job, timestamp)
      accept(job, timestamp) { __getobj__.enqueue_at(job, timestamp) }
    end

    private

    def accept(job, timestamp)
      yield.tap { |accepted| record(job, accepted, timestamp) }
    rescue StandardError
      invalidate
      raise
    end

    def transaction_open?
      return false unless defined?(::ActiveRecord::Base)

      ::ActiveRecord::Base.connection_handler.connection_pool_list(:all).any? do |pool|
        pool.active_connection?&.transaction_open?
      end
    end

    def invalidate
      @incomplete = true
      @trace&.enqueue(nil)
    end

    def record(job, accepted, timestamp)
      return invalidate if @owner != Thread.current || @jobs.length >= 1024

      id = job.provider_job_id.to_s
      return invalidate if id.empty?

      args = descriptor(job, accepted, timestamp)
      return invalidate unless args

      @trace&.enqueue(id)
      @jobs << { id:, kind: job.class.name, args: }
    rescue StandardError
      # A probe failure must not retry a successful enqueue.
      invalidate
    end

    def descriptor(job, accepted, timestamp)
      data = case @provider
             when SIDEKIQ then sidekiq_payload(job, accepted, timestamp)
             when SOLID_QUEUE then solid_queue_payload(accepted)
             end
      return unless data && data['job_id'] == job.job_id && data['job_class'] == job.class.name

      { queue: data.fetch('queue_name'), arguments: data.fetch('arguments'),
        scheduled_at: timestamp && Time.at(timestamp).utc.iso8601(6) }
    end

    def stored_entry(job, id, timestamp)
      require 'sidekiq/api'
      entry = Sidekiq::ScheduledSet.new.find_job(id) if timestamp
      return if entry && entry.score != timestamp

      entry || Sidekiq::Queue.new(job.queue_name).find_job(id)
    end

    def sidekiq_payload(job, id, timestamp)
      return unless id == job.provider_job_id

      entry = stored_entry(job, id, timestamp)
      return unless entry&.queue == job.queue_name

      entry.item.fetch('args').fetch(0)
    end

    def solid_queue_payload(accepted)
      # An open transaction can still roll the enqueue back.
      return if SolidQueue::Job.current_transaction.open?

      accepted.arguments if accepted.persisted?
    end
  end
end
