# frozen_string_literal: true

ENV['RAILS_ENV'] = 'test'
ENV.delete('EQUIV_SQL_EVENTS')

require 'tmpdir'
require 'fileutils'
require 'active_record'
require_relative '../apps/rails/config/environment'
require_relative '../../src/equivalence/native/mysql/active_record'

versions = [RUBY_VERSION, Rails.version].map { |v| v.split('.').first(2).join('.') }
abort "Expected Ruby and Rails #{ARGV.inspect}, got #{versions.inspect}" unless versions == ARGV
abort 'Active Record version differs from Rails' unless ActiveRecord.version.to_s == Rails.version
Rails.application.env_config['action_dispatch.show_exceptions'] = :none

# Store one row per successful quote, rolling back rejected requests.
class QuoteRequest < ActiveRecord::Base
  before_save :check_units, if: -> { units == 4 }
  after_commit :publish
  after_rollback :discard

  def check_units; end
  def publish; end
  def discard; end
end

ActiveRecord::Base.establish_connection(adapter: 'sqlite3', database: ':memory:')
QuoteRequest.with_connection do |db|
  db.create_table(:quote_requests) { |table| table.integer :units, null: false }
end

QuotesController.before_action(only: :show) do
  render json: { error: 'denied' }, status: 403 if params[:deny] == '1'
end

QuotesController.around_action(only: :show) do |controller, action|
  units = controller.params.expect(:units)
  QuoteRequest.transaction do
    QuoteRequest.create!(units:)
    raise 'Unexpected read after write' unless QuoteRequest.where(units:).pluck(:units) == [units.to_i]

    action.call
    raise ActiveRecord::Rollback if controller.response.status >= 400
  end
end

cases = {
  '/quotes/04?units=99' => [200, { 'total' => 18 }],
  '/quotes/13' => [422, { 'error' => 'units' }],
  '/quotes/4?deny=1' => [403, { 'error' => 'denied' }]
}

# The native probe boots Rack and records each dispatched request on disk.
records, statements = Equivalence::SQLTrace.capture do
  Dir.mktmpdir do |dir|
    native = File.expand_path('../../src/equivalence/native', __dir__)
    FileUtils.cp(File.join(native, 'notification_topics.json'), dir)
    %w[observe input_observations boundary_events result_events callback_trace notification_trace
       rails_trace dispatch_trace dispatch_sites].each do |name|
      FileUtils.cp(File.join(native, "#{name}.rb"), dir)
    end
    File.write(File.join(dir, 'requests.json'), JSON.generate(cases.keys))
    load File.join(dir, 'observe.rb')
    JSON.parse(File.read(File.join(dir, 'events.json')))
  end
end

raise 'Missing request records' unless records.map { |r| r.fetch('path') } == cases.keys

callbacks = records.map { |r| r.fetch('callbacks') }
notifications = records.map { |r| r.fetch('notifications') }
raise 'Missing controller event' unless notifications.all? do |capture|
  capture.fetch('events').any? { |event| event['name'] == 'process_action.action_controller' }
end
raise 'Missing callback evidence' unless callbacks.all? { |c| c.fetch('complete') }

filters = callbacks.map do |capture|
  capture.fetch('events').filter_map do |event|
    next unless %w[check_units publish discard].include?(event['method'])

    event.values_at('target', 'chain', 'kind', 'method', 'after_sql')
  end
end
expected = [[['QuoteRequest', 'save', 'before', 'check_units', 1],
             ['QuoteRequest', 'commit', 'after', 'publish', 4]],
            [['QuoteRequest', 'rollback', 'after', 'discard', 4]], []]
raise "Wrong callback dispatch #{filters.inspect}" unless filters == expected

_, foreign = Equivalence::CallbackTrace.capture do
  Fiber.new { QuoteRequest.new.run_callbacks(:save) { true } }.resume
end
raise 'Cross-fiber callbacks attributed to the caller' if foreign[:complete] || foreign[:events].any?

records.each do |record|
  path = record.fetch('path')
  raise "Incomplete trace for #{path}" if record.fetch('partial') || record.fetch('pattern') != 'QuotesController#show'

  body = JSON.parse(Base64.strict_decode64(record.fetch('body')))
  raise "Unexpected response for #{path}" unless [record.fetch('status'), body] == cases.fetch(path)
end

queries = records.map do |record|
  record.fetch('events').filter_map { |event| event.fetch('text') if event['phase'] == 'mysql' }
end
operations = queries.map { |sql| sql.map { |s| s.split.first.upcase } }
expected = [%w[BEGIN INSERT SELECT COMMIT], %w[BEGIN INSERT SELECT ROLLBACK], []]
raise "Unexpected SQL order #{operations.inspect}" unless operations == expected
raise 'SQL probes disagree' unless queries.flatten == statements.map { |s| s.fetch(:sql) }
raise 'Partial SQL trace' if statements.any? { |s| s[:error] }
raise 'Unexpected stored quotes' unless QuoteRequest.pluck(:units) == [4]

binds = statements.filter_map { |s| [s[:before], s[:args]] unless s.fetch(:args).empty? }
expected_binds = %w[04 04 13 13].map { |raw| [[raw], [raw.to_i]] }
raise 'Unexpected SQL binds' unless binds == expected_binds

inputs = records.first.fetch('observations')
read = inputs.find { |event| event['op'] == 'read' && event['key'] == 'units' }
raise 'Missing parameter read' unless read

converted = inputs.any? do |event|
  event['op'] == 'to_i' && event['input'] == read.fetch('value') && event['value'] == 'n:4'
end
raise 'Missing conversion' unless converted

require_relative 'associations'
require_relative 'dispatch'

puts "Ruby #{RUBY_VERSION}, Rails #{Rails.version}, Active Record #{ActiveRecord.version}, json #{JSON::VERSION}"
