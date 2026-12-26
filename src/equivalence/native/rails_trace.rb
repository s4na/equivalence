# frozen_string_literal: true

require_relative 'callback_trace'
require_relative 'notification_trace'

module Equivalence
  # Reuse the same probes in the request runner and in opt-in test drivers.
  module RailsTrace
    def self.capture(sql = nil, &)
      (result, callbacks), notifications = NotificationTrace.capture { CallbackTrace.capture(sql, &) }
      [result, { callbacks:, notifications: }]
    end
  end
end
