# frozen_string_literal: true

require_relative 'queue_trace'

module Equivalence
  # Trusted test apps only. This consumes one real queue entry. Use a private
  # queue with no other producers or consumers and promote scheduled work first.
  class QueueWorker
    def self.perform(job, base: ActiveJob::Base)
      raise 'Expected a test process' unless Rails.env.test?

      adapter = base.queue_adapter
      adapter = adapter.__getobj__ if adapter.is_a?(QueueTrace)
      new(job).perform(adapter.class.name)
    end
    private_class_method :new

    def initialize(job)
      descriptor = job.deep_stringify_keys
      @id = descriptor.fetch('id')
      @kind = descriptor.fetch('kind')
      args = descriptor.fetch('args')
      @queue = args.fetch('queue')
      @arguments = args.fetch('arguments')
      raise 'Expected a single queue' unless @queue.match?(/\A[\w:.-]+\z/)
    end

    def perform(adapter)
      case adapter
      when QueueTrace::SOLID_QUEUE then solid_queue
      when QueueTrace::SIDEKIQ then sidekiq
      else raise 'Unsupported queue adapter'
      end
    end

    private

    def matches?(id, data)
      data.is_a?(Hash) && @id == id.to_s && @kind == data['job_class'] && @queue == data['queue_name'] &&
        @arguments.eql?(data['arguments'])
    end

    def solid_queue
      claim = SolidQueue::ReadyExecution.claim([@queue], 1, Process.pid).first
      raise 'Expected ready work' unless claim

      unless matches?(claim.job_id, claim.job.arguments)
        claim.release
        raise 'Unexpected Solid Queue job'
      end
      claim.perform
    end

    def sidekiq
      require 'sidekiq/processor'
      # Rails and Sidekiq expose this alias for different wrapper classes.
      # Resolve it before retrieve_work removes an entry from Redis.
      wrapper = ActiveJob::QueueAdapters::SidekiqAdapter::JobWrapper.name
      capsule = Sidekiq::Capsule.new('equivalence', Sidekiq.default_configuration)
      capsule.queues = [@queue]
      unit = capsule.fetcher.retrieve_work
      raise 'Expected ready work' unless unit

      process(capsule, unit, wrapper)
    ensure
      capsule&.local_redis_pool&.shutdown(&:close)
    end

    def expected?(unit, wrapper)
      item = Sidekiq.load_json(unit.job)
      item['class'] == wrapper && matches?(item['jid'], item.dig('args', 0))
    rescue JSON::ParserError, TypeError, NoMethodError
      false
    end

    def process(capsule, unit, wrapper)
      unless expected?(unit, wrapper)
        unit.requeue
        raise 'Unexpected Sidekiq job'
      end
      # Sidekiq 8 exposes a public thread loop but no public single-step API.
      Sidekiq::Processor.new(capsule).send(:process, unit)
    end
  end
end
