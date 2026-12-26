# frozen_string_literal: true

require_relative 'boot'

# Use real adapters and consume one provider entry per worker invocation.
module Check
  extend ActiveSupport::Testing::TimeHelpers

  module_function

  def capture(&)
    ((result, callbacks), jobs), _, marks = Equivalence::SQLTrace.capture(enqueues: true) do |trace|
      Equivalence::QueueTrace.capture(trace) { Equivalence::CallbackTrace.capture(trace, &) }
    end
    raise 'Missing queue evidence' unless jobs && marks
    raise 'Mismatched markers' unless jobs.pluck(:id) == marks.pluck(:id)
    raise "Incomplete callbacks #{callbacks}" unless callbacks[:complete]

    [result, jobs, callbacks.fetch(:events).select { |event| event[:target] == 'DeliverJob' }]
  end

  def accepted(jobs, number, at: nil)
    raise "Expected one job, got #{jobs}" unless jobs.one?

    job = jobs.first
    expected = { queue: DeliverJob::QUEUE, arguments: [number], scheduled_at: at&.utc&.iso8601(6) }
    raise "Wrong descriptor #{job}" unless job[:kind] == 'DeliverJob' && job[:args] == expected

    job
  end

  def ready(adapter)
    if adapter == :solid_queue
      SolidQueue::ReadyExecution.queued_as(DeliverJob::QUEUE).pluck(:job_id).map(&:to_s)
    else
      Sidekiq::Queue.new(DeliverJob::QUEUE).map(&:jid).reverse
    end
  end

  def perform(adapter, job)
    _, jobs, events = capture { Equivalence::QueueWorker.perform(JSON.parse(JSON.generate(job))) }
    raise 'Missing around_perform' unless events.any? { |e| e[:kind] == 'around' && e[:chain] == 'perform' }
    raise 'Work left in the queue' unless ready(adapter).empty?

    jobs
  end

  def rejected
    result, jobs, events = capture { DeliverJob.perform_later(-1) }
    raise 'Missing aborted enqueue' unless events.any? { |e| e[:kind] == 'halt' && e[:chain] == 'enqueue' }
    raise 'Unexpected enqueue after abort' unless result == false && jobs.empty? && DeliverJob.events == [:before]
  end

  def rolled_back(adapter)
    _, jobs = capture do
      ActiveRecord::Base.transaction do
        DeliverJob.perform_later(1)
        raise ActiveRecord::Rollback
      end
    end
    raise 'Published after rollback' unless jobs.empty? && ready(adapter).empty?
  end

  def check_enqueues(events)
    order = events.select { |e| e[:chain] == 'enqueue' }.pluck(:kind, :after_jobs)
    raise "Unexpected enqueue #{order}" unless order.include?(['before', 0]) && order.include?(['after', 1])
  end

  def accepted_after_commit(adapter)
    DeliverJob.events.clear
    _, jobs, events = capture { ActiveRecord::Base.transaction { DeliverJob.perform_later(2) } }
    check_enqueues(events)
    reject_unrelated(adapter, jobs.first)
    children = perform(adapter, accepted(jobs, 2))
    expected = [:before, :after, :start, [2, 1], :finish]
    raise "Unexpected callbacks #{DeliverJob.events}" unless DeliverJob.events == expected && children.empty?
  end

  def reject_unrelated(adapter, job)
    QueueChecks.verify_missing_wrapper(job) if adapter == :sidekiq
    Equivalence::QueueWorker.perform(job.merge(id: 'other'))
    raise 'Consumed unexpected work'
  rescue RuntimeError => e
    raise unless e.message.start_with?('Unexpected Solid Queue job', 'Unexpected Sidekiq job')
    raise 'Lost the job' unless ready(adapter) == [job[:id]]
  end

  def deferred(adapter, at)
    _, jobs = capture { DeliverJob.set(wait_until: at).perform_later(0) }
    job = accepted(jobs, 0, at:)
    QueueChecks.dispatch_due(adapter)
    raise 'Premature dispatch' unless ready(adapter).empty?

    travel_to(at)
    QueueChecks.dispatch_due(adapter)
    retried = accepted(perform(adapter, job), 0, at: at + 60)
    raise 'Lost retry identity' if retried[:id] == job[:id]

    retried
  end

  def retry_once(adapter)
    DeliverJob.events.clear
    at = Time.current.change(usec: 0) + 120
    retried = deferred(adapter, at)
    travel_to(at + 60)
    QueueChecks.dispatch_due(adapter)
    children = perform(adapter, retried)
    expected = [:before, :after, :start, [0, 1], :before, :after, :start, [0, 2], :finish]
    raise "Unexpected retry #{DeliverJob.events}" unless DeliverJob.events == expected && children.empty?
  ensure
    travel_back
  end

  def run(adapter)
    ActiveJob::Base.queue_adapter = adapter
    QueueChecks.verify_incomplete_capture
    DeliverJob.events.clear
    rejected
    rolled_back(adapter)
    accepted_after_commit(adapter)
    retry_once(adapter)
    puts "#{adapter} accepted, deferred, ran callbacks and retried"
  end
end

Check.run(:solid_queue)
Check.run(:sidekiq)
