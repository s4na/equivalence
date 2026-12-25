# frozen_string_literal: true

require 'socket'

module Equivalence
  # Capture a single synchronous test request in an isolated Rails process.
  # Include transaction notifications, even when a rollback returns HTTP 200.
  class SQLTrace
    def self.capture(&)
      trace = new
      result = ActiveSupport::Notifications.subscribed(trace.method(:record), 'sql.active_record', &)
      [result, trace.statements]
    end

    attr_reader :statements

    def initialize
      @statements = []
    end

    def record(event)
      payload = event.payload
      return if payload[:cached] || payload[:name] == 'SCHEMA'

      entry = statement(payload)
      entry[:error] = true unless mark_statement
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

    def statement(payload)
      query = payload.fetch(:sql)
      args = payload[:type_casted_binds]
      args = args.call if args.respond_to?(:call)
      args ||= []
      return { sql: '', args: [], error: true } unless [query, *args].all? { |value| supported?(value) }

      entry = { sql: query, args: }
      entry[:error] = true if payload[:exception] || payload[:async]
      entry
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
