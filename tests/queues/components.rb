# frozen_string_literal: true

ENV['RAILS_ENV'] = 'test'
ENV['DATABASE_URL'] = 'sqlite3::memory:'

require 'tmpdir'
require 'rails/all'
require_relative '../../src/equivalence/native/rails_trace'

# Exercise the installed framework components with no external delivery.
module Components
  PRIVATE = 'private-component-probe'

  # Keep delivery, storage and job processing local to this test process.
  class Application < Rails::Application
    config.load_defaults 8.1
    config.eager_load = false
    config.secret_key_base = SecureRandom.hex(64)
    config.logger = Logger.new(nil)
    config.action_mailer.delivery_method = :test
    config.action_mailbox.incinerate = false
    config.action_cable.cable = { 'adapter' => 'test' }
    config.active_job.queue_adapter = :inline
    config.active_storage.service = :local
  end

  # Emit a complete message suitable for a round trip through the mailbox.
  class ReceiptMailer < ActionMailer::Base
    def receipt
      mail(from: 'sender@example.invalid', to: 'recipient@example.invalid', subject: PRIVATE, body: PRIVATE)
    end
  end

  # Read the message through the stored attachment.
  class ReplyMailbox < ActionMailbox::Base
    def process
      raise 'Unexpected inbound content' unless mail.subject == PRIVATE
    end
  end

  module_function

  def setup(directory)
    config = Application.config
    config.root = directory
    config.active_storage.service_configurations = { local: { service: 'Disk', root: File.join(directory, 'files') } }
    Application.initialize!
    migrate
  end

  def migrate
    raise 'Expected ephemeral SQLite' unless ActiveRecord::Base.connection_db_config.database == ':memory:'

    ActiveRecord::Migration.verbose = false
    %w[activestorage actionmailbox].each do |gem|
      Dir[File.join(Gem.loaded_specs.fetch(gem).full_gem_path, 'db/migrate/*.rb')].each { |path| require path }
    end
    CreateActiveStorageTables.migrate(:up)
    CreateActionMailboxTables.migrate(:up)
  end

  def observe(*names, &)
    result, capture = Equivalence::RailsTrace.capture(&)
    raise 'Leaked application data' if JSON.generate(capture).include?(PRIVATE)

    evidence = capture.fetch(:notifications)
    raise 'External delivery assumed' if evidence[:complete] || !evidence.fetch(:gaps).include?('external_effect')

    verify_events(evidence[:events], names)
    [result, evidence[:events]]
  end

  def verify_events(events, names)
    counts = events.reject { |e| e[:failed] }.pluck(:name).tally
    names.each { |name| raise "Expected one #{name}, got #{counts}" unless counts[name] == 1 }
  end

  def mail
    observe('process.action_mailer', 'deliver.action_mailer') { ReceiptMailer.receipt.deliver_now }
    delivered = ActionMailer::Base.deliveries
    raise 'Expected test delivery' unless delivered.one? && delivered.first.subject == PRIVATE

    incoming = ActionMailbox::InboundEmail.create_and_extract_message_id!(delivered.first.to_s, status: :processing)
    observe('process.action_mailbox') { ReplyMailbox.receive(incoming) }
    raise 'Missing inbound delivery' unless incoming.reload.delivered?
  end

  def storage
    key, events = observe('service_upload.active_storage', 'service_download.active_storage',
                          'service_delete.active_storage') do
      blob = ActiveStorage::Blob.create_and_upload!(key: PRIVATE, io: StringIO.new(PRIVATE), filename: 'receipt.txt')
      raise 'Missing bytes' unless blob.download == PRIVATE

      blob.purge
      blob.key
    end
    raise 'File left behind' if ActiveStorage::Blob.service.exist?(key) || ActiveStorage::Blob.exists?(key:)

    events.find { |e| e[:name] == 'service_upload.active_storage' }.fetch(:fingerprint)
  end

  def broadcast(channel)
    _, events = observe('broadcast.action_cable') { ActionCable.server.broadcast(channel, { body: PRIVATE }) }
    messages = ActionCable.server.pubsub.broadcasts(channel)
    raise 'Unexpected broadcast' unless messages.one? && JSON.parse(messages.first) == { 'body' => PRIVATE }

    events.find { |e| e[:name] == 'broadcast.action_cable' }.fetch(:fingerprint)
  end

  def rich_text
    rendered, report = Equivalence::RailsTrace.capture do
      ActionText::Content.new("<p>#{PRIVATE}</p>").to_rendered_html_with_layout.to_s
    end
    raise 'Missing rendered text' unless rendered.include?(PRIVATE)
    raise 'Leaked rich text' if JSON.generate(report).include?(PRIVATE)

    events = report[:notifications][:events]
    raise 'Missing Action Text rendering' unless events.any? { |e| e[:family] == 'action_view' }
  end
end

Dir.mktmpdir do |directory|
  Components.setup(directory)
  Components.mail
  Components.storage
  first = Components.broadcast(Components::PRIVATE)
  raise 'Channel change not detected' if first == Components.broadcast("#{Components::PRIVATE}-next")

  Components.rich_text
end
puts 'Observed mail delivery and receipt, disk operations, broadcasts and rich text rendering'
