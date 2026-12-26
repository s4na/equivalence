# frozen_string_literal: true

ENV['RAILS_ENV'] = 'test'

require 'active_support'
require 'active_support/notifications'
require 'json'
require_relative '../../src/equivalence/native/notification_trace'

# Exercise the real notification bus before the fixture adds log subscribers.
def capture(&)
  Equivalence::NotificationTrace.capture(&).last
end

def emit(name, payload = {})
  ActiveSupport::Notifications.instrument(name, payload)
end

def events_for(name, **fields)
  capture { emit(name, fields) }
end

names = %w[deliver.action_mailer process.action_mailbox service_upload.active_storage
           broadcast.action_cable enqueue.active_job]
evidence = capture do
  names.each { |name| emit(name, key: 'hidden', message: 'hidden', params: ['hidden']) }
  emit('hidden.action_text')
  emit('hidden.custom')
end
events = evidence.fetch(:events)
raise 'Event identity changed' unless events.map { |e| e[:name] } == names + %w[unknown.action_text custom]
raise 'Delivery assumed' if evidence[:complete] || events.any? { |e| !e[:effect] }
raise 'Missing effect gaps' unless evidence[:gaps] == %w[custom_event external_effect unknown_event]
raise 'Unfiltered application data' if JSON.generate(evidence).include?('hidden')

disabled = events_for('deliver.action_mailer', perform_deliveries: false)
raise 'Disabled mail credited' unless disabled[:gaps] == %w[delivery_disabled external_effect]

def token(value)
  events_for('service_upload.active_storage', key: value).fetch(:events).first.fetch(:fingerprint)
end

key = token('4')
raise 'Unstable key' unless key == token('4')
raise 'Lost key type' if key == token(4)
raise 'Key omitted' if key == token('5')

opaque = Object.new
def opaque.to_s
  abort 'Application object coerced to a string'
end
unreadable = events_for('service_upload.active_storage', key: opaque)
raise 'Uninterpreted payload' unless unreadable[:gaps].include?('unsupported_payload')
raise 'Omitted async gap' unless events_for('sql.active_record', async: true)[:gaps] == ['async_query']

empty = capture { nil }
raise 'Silent acceptance' if empty[:complete] || empty[:gaps] != ['no_events']

handle = nil
open_event = capture do
  handle = ActiveSupport::Notifications.instrumenter.build_handle('enqueue.active_job', {})
  handle.start
end
handle.finish
raise 'Accepted unfinished work' unless open_event[:gaps].include?('unfinished_event') && open_event[:events].empty?

foreign = capture do
  Thread.new { emit('enqueue.active_job') }.value
  Fiber.new { emit('process.action_mailbox') }.resume
end
raise 'Foreign notification attributed' unless foreign[:events].empty?
raise 'Missing scope gaps' unless foreign[:gaps] == %w[cross_fiber cross_thread no_events]

limit = Equivalence::NotificationTrace::LIMIT
overflow = capture { (limit + 1).times { emit('render_template.action_view') } }
raise 'Unbounded events' unless overflow[:events].size == limit && overflow[:gaps] == ['event_limit']

failed = capture do
  ActiveSupport::Notifications.instrument('deliver.action_mailer') { raise 'hidden' }
rescue RuntimeError => e
  raise unless e.message == 'hidden'
end
raise 'Exception handling changed' unless failed[:events].first[:failed] && failed[:gaps].include?('failed_event')
raise 'Exception leaked' if JSON.generate(failed).include?('hidden')

require 'active_record'
require 'rack/mock'
require_relative '../apps/rails/config/environment'

client = Rack::MockRequest.new(Rails.application)
response, request = Equivalence::NotificationTrace.capture { client.get('/quotes/04', 'HTTP_HOST' => 'localhost') }
raise 'Unexpected response' unless response.status == 200 && JSON.parse(response.body) == { 'total' => 18 }
raise 'Unexpected request gap' unless request[:complete]
raise 'No controller' unless request[:events].any? { |e| e[:name] == 'process_action.action_controller' }
raise 'Path leaked' if JSON.generate(request).include?('/quotes')

html, view = Equivalence::NotificationTrace.capture { ActionController::Base.render(inline: 'hello') }
raise 'Template did not run' unless html == 'hello' && view[:events].any? { |e| e[:family] == 'action_view' }
raise 'Unrecognized template event' unless view[:complete]

ActiveRecord::Base.establish_connection(adapter: 'sqlite3', database: ':memory:')
query = capture { ActiveRecord::Base.with_connection { |db| db.select_value("SELECT 'hidden'") } }
raise 'No database evidence' unless query[:events].any? { |e| e[:name] == 'sql.active_record' }
raise 'SQL leaked' if JSON.generate(query).include?('hidden')

cache = ActiveSupport::Cache::MemoryStore.new
write = capture { cache.write('hidden', 'value') }
read = capture { cache.read('hidden') }
raise 'Missed a cache write' unless write[:gaps] == ['external_effect']
raise 'Unrecognized cache read' unless read[:complete] && read[:events].first[:name] == 'cache_read.active_support'
raise 'Cache key leaked' if JSON.generate([write, read]).include?('hidden')

puts "Observed Rails #{Rails.version} dispatch, rendering, SQL and cache notifications"
