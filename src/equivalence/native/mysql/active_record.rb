# frozen_string_literal: true

require 'socket'

module Equivalence
  # Capture a single synchronous test request in an isolated Rails process.
  # Include transaction notifications, even when a rollback returns HTTP 200.
  class SQLTrace
    def self.capture(enqueues: false, &block)
      trace = new
      result = ActiveSupport::Notifications.subscribed(trace.method(:record), 'sql.active_record') do
        enqueues ? block.call(trace) : block.call
      end
      enqueues ? [result, trace.statements, trace.enqueues] : [result, trace.statements]
    end

    attr_reader :statements

    def initialize
      @statements = []
      @owner = Thread.current
      @enqueues = []
    end

    def enqueues
      @enqueues.dup unless @incomplete
    end

    # Mark a job as soon as the queue accepts it. nil means incomplete
    # evidence, distinct from a complete trace with no publications.
    def enqueue(id)
      return if @incomplete

      if @owner != Thread.current || @enqueues.length >= 1024 || !id.is_a?(String) || id.empty? || !supported?(id)
        @incomplete = true
        return
      end

      @enqueues << { id: id.dup, after: @statements.length }
    end

    def record(event)
      payload = event.payload
      return if payload[:cached] || payload[:name] == 'SCHEMA'

      entry = statement(payload)
      entry[:error] = true unless mark_statement
      @incomplete = true if entry[:error] || @owner != Thread.current
      @statements << entry
    end

    private

    # Only the zero-based position crosses this connection.
    def mark_statement
      endpoint = ENV.fetch('EQUIV_SQL_EVENTS') { return true }

      match = /\A127\.0\.0\.1:(\d{1,5})\z/.match(endpoint)
      return false unless match && (1..65_535).cover?(match[1].to_i)

      Socket.tcp('127.0.0.1', match[1].to_i, connect_timeout: 2) do |socket|
        socket.timeout = 2
        socket.puts "SQL #{@statements.length}"
        socket.gets(4) == "OK\n"
      end
    rescue SystemCallError, IOError
      false
    end

    def driver_values(args)
      args = args.call if args.respond_to?(:call)
      snapshot(args || [])
    rescue StandardError
      nil
    end

    def statement(payload)
      query = payload.fetch(:sql)
      args = driver_values(payload[:type_casted_binds])
      return { sql: '', args: [], error: true } unless supported?(query) && args

      entry = { sql: query, args: }
      before = original_values(payload[:binds], args)
      entry[:before] = before if before
      entry[:error] = true if payload[:exception] || payload[:async]
      entry
    end

    def snapshot(values)
      values.map(&:dup) if values.is_a?(Array) && values.all? { |value| supported?(value) }
    end

    def original_values(binds, args)
      return unless binds.is_a?(Array) && !binds.empty? && binds.size == args.size

      snapshot(binds.map(&:value_before_type_cast))
    rescue StandardError
      nil
    end

    # Reject values that cannot be represented faithfully in JSON.
    def supported?(value)
      case value
      when String then [Encoding::US_ASCII, Encoding::UTF_8].include?(value.encoding) && value.valid_encoding?
      when Float then value.finite?
      when nil, Integer, true, false then true
      end
    end
  end
end
