# frozen_string_literal: true

require 'digest/sha2'
require 'json'

module Equivalence
  # Synchronous, supplemental Rails evidence in a trusted test process. Event
  # names and payload keys may contain application data. Only emit fixed labels.
  module NotificationTopics
    SCALARS = [String, Symbol, Integer, NilClass, TrueClass, FalseClass].freeze
    DIAGNOSTICS = JSON.parse(File.read(File.join(__dir__, 'notification_topics.json')), freeze: true)

    # Even a successful notification cannot certify delivery, persistence
    # or visibility outside this request. Require separate effect evidence.
    EFFECTS = {
      'action_controller' => %w[send_file send_data send_stream write_fragment expire_fragment],
      'action_cable' => %w[perform_action broadcast transmit transmit_subscription_confirmation
                           transmit_subscription_rejection],
      'action_mailer' => %w[process deliver],
      'action_mailbox' => %w[process],
      'active_storage' => %w[preview transform analyze service_upload service_streaming_download
                             service_download_chunk service_download service_delete service_delete_prefixed
                             service_exist service_url service_update_metadata service_compose service_mirror],
      'active_job' => %w[enqueue enqueue_at enqueue_retry enqueue_all perform_start perform retry_stopped
                         discard interrupt resume step step_skipped step_started],
      'active_support' => %w[cache_write cache_write_multi cache_increment cache_decrement cache_delete
                             cache_delete_multi cache_delete_matched cache_cleanup cache_prune]
    }.freeze

    FAMILIES = (DIAGNOSTICS.keys | EFFECTS.keys | %w[action_text active_model]).freeze
    TOPICS = [DIAGNOSTICS, EFFECTS].each_with_object({}) do |groups, topics|
      groups.each do |family, actions|
        actions.each do |action|
          name = "#{action}.#{family}".freeze
          topics[name] = { name:, family:, effect: groups.equal?(EFFECTS) }.freeze
        end
      end
    end.freeze

    # Only primitive fields participate. Never stringify an application object
    # or serialize request parameters, SQL, messages or exception descriptions.
    FIELDS = {
      'action_controller' => %i[status],
      'action_dispatch' => %i[status],
      'action_view' => %i[count cache_hits],
      'active_record' => %i[cached async row_count affected_rows record_count outcome],
      'active_support' => %i[key hit amount],
      'active_job' => %i[aborted enqueued_count],
      'active_storage' => %i[service key prefix checksum exist],
      'action_mailer' => %i[perform_deliveries],
      'action_cable' => %i[broadcasting]
    }.freeze
  end

  # ActiveSupport's evented subscriber receives starts, finishes and direct
  # publications. A missing or unsupported observation leaves a gap.
  class NotificationTrace
    include NotificationTopics

    LIMIT = 4096

    def self.capture(&)
      recorder = new
      result = ActiveSupport::Notifications.subscribed(recorder, &)
      [result, recorder.report]
    end

    def initialize
      @thread = Thread.current
      @fiber = Fiber.current
      @pending = 0
      @events = []
      @gaps = {}
    end

    def report
      gap('no_events') if @events.empty?
      gap('unfinished_event') unless @pending.zero?
      { events: @events.dup, complete: @gaps.empty?, gaps: @gaps.keys.sort }
    end

    # Observe starts too. A thread can start work inside the block and finish
    # after unsubscribe. Never attribute another execution context's data here.
    def start(_name, _id, _payload)
      @pending += 1 if owner?
    end

    def finish(name, _id, payload)
      return unless owner?

      @pending -= 1
      record(name, payload)
    end

    def publish(name, *args)
      record(name, args.last) if owner?
    end

    private

    def gap(code)
      @gaps[code] = true
    end

    def owner?
      if !@thread.equal?(Thread.current)
        gap('cross_thread')
      elsif !@fiber.equal?(Fiber.current)
        gap('cross_fiber')
      else
        return true
      end
      false
    end

    def unknown(name)
      family = FAMILIES.find { |suffix| name.end_with?(".#{suffix}") } if name.is_a?(String)
      gap(family ? 'unknown_event' : 'custom_event')
      { name: family ? "unknown.#{family}" : 'custom', family: family || 'custom', effect: true }
    end

    def record(name, payload)
      return gap('event_limit') if @events.size >= LIMIT

      topic = TOPICS[name]
      gap('external_effect') if topic && topic[:effect]
      entry = (topic || unknown(name)).merge(failed: false)
      @events << entry
      observe(entry, payload) if topic
    rescue StandardError
      gap('unsupported_payload')
    end

    def observe(entry, payload)
      return gap('unsupported_payload') unless payload.is_a?(Hash)

      entry[:failed] = %i[exception exception_object error].any? { |key| payload.fetch(key, nil) }
      gap('failed_event') if entry[:failed]
      check_status(entry[:name], payload)
      fingerprint(entry, payload)
    end

    def check_status(name, payload)
      gap('delivery_disabled') if name == 'deliver.action_mailer' && !payload.fetch(:perform_deliveries, true)
      gap('async_query') if name == 'sql.active_record' && payload.fetch(:async, false)
    end

    def primitive(value)
      type = Kernel.instance_method(:class).bind_call(value)
      return unless SCALARS.include?(type)

      raw = type == String ? value : value.to_s
      return if String.instance_method(:bytesize).bind_call(raw) > 4096

      bytes = String.new(raw, encoding: Encoding::BINARY)
      "#{type}:#{bytes.bytesize}:".b << bytes
    end

    def fingerprint(entry, payload)
      fields = FIELDS.fetch(entry[:family], []).select { |key| payload.key?(key) }
      return if fields.empty?

      digest = Digest::SHA256.new
      fields.each do |key|
        token = primitive(payload.fetch(key))
        return gap('unsupported_payload') unless token

        digest << key.to_s << token
      end
      entry[:fingerprint] = digest.hexdigest
    end
  end
end
