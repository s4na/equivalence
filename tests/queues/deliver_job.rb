# frozen_string_literal: true

# Observe the callbacks for accepted, rejected and retried jobs.
class DeliverJob < ActiveJob::Base
  QUEUE = "delivery_#{SecureRandom.hex(6)}".freeze
  class_attribute :events, default: []

  queue_as QUEUE
  self.enqueue_after_transaction_commit = true
  retry_on IOError, wait: 60, attempts: 2, jitter: 0

  before_enqueue do
    events << :before
    throw :abort if arguments.first.negative?
  end
  after_enqueue { events << :after }
  around_perform do |_, perform|
    events << :start
    perform.call
    events << :finish
  end

  def perform(number)
    events << [number, executions]
    raise IOError if number.zero? && executions == 1
  end
end
