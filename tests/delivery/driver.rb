# frozen_string_literal: true

require 'json'
require 'action_mailer'
require 'net/http'

# Use the real SMTP transport, including the same connection settings for
# the control and the operation. No address is resolved through a mail relay.
class NoticeMailer < ActionMailer::Base
  self.delivery_method = :smtp
  self.smtp_settings = {
    address: '127.0.0.1', port: Integer(ENV.fetch('EQUIV_SMTP_PORT')),
    domain: 'example.invalid', enable_starttls_auto: false, open_timeout: 3, read_timeout: 3
  }

  def notice(from, to, subject, body)
    mail(from:, to:, subject:, body:, content_type: 'text/plain')
  end
end

def post(path, body)
  target = URI(ENV.fetch('EQUIV_HTTP_URL'))
  raise 'Expected a local receiver' unless target.host == '127.0.0.1'

  response = Net::HTTP.new(target.host, target.port, nil).post(path, body, 'Content-Type' => 'text/plain')
  raise 'Expected acceptance' unless response.code == '204'
end

def publish(value)
  post('/notice', value)
  return if ARGV.include?('drop')

  recipient = ARGV.include?('address') ? 'other@example.invalid' : 'reader@example.invalid'
  NoticeMailer.notice('sender@example.invalid', recipient, 'Update', value).deliver_now
end

def controls(token)
  post("/_equiv/#{token}", '')
  probe = 'probe@example.invalid'
  NoticeMailer.notice(probe, probe, token, 'probe').deliver_now
end

spec = JSON.parse($stdin.readline)
token = ENV.fetch('EQUIV_DELIVERY_TOKEN')
controls(token)
reply = { delivery: { token:, completed: true } }
if ARGV.include?('record')
  require_relative '../../src/equivalence/native/rails_trace'
  input = spec.key?('job') ? spec.fetch('job').fetch('args') : spec
  _, rails = Equivalence::RailsTrace.capture(-> { 0 }) { publish(input.fetch('value')) unless input['silent'] }
  reply.merge!(sql: [], rails:)
  if spec.key?('job')
    reply.merge!(id: spec.fetch('job').fetch('id'), token: spec.fetch('token'), status: 'completed', jobs: [])
  else
    reply[:http] = { status: 200, body: {} }
  end
else
  publish(spec.fetch('value')) unless spec['silent']
end
puts JSON.generate(reply)
