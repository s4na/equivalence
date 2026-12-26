# frozen_string_literal: true

require_relative 'callback_trace'
require_relative 'dispatch_trace'
require_relative 'notification_trace'

module Equivalence
  # Reuse the same probes in the request runner and in opt-in test drivers.
  module RailsTrace
    def self.capture(sql = nil, root: nil, &)
      ((result, callbacks), dispatch), notifications = NotificationTrace.capture do
        DispatchTrace.capture(root:) { CallbackTrace.capture(sql, &) }
      end
      [result, { callbacks:, notifications:, dispatch: }]
    end
  end
end
