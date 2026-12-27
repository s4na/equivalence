# frozen_string_literal: true

require 'json'
require 'open3'
require 'rbconfig'

# Exercise the same interpreter and built-in Prism as the offline scanner.
scanner = File.expand_path('../../src/equivalence/native/statuses.rb', __dir__)
sources = {
  'app/controllers/items_controller.rb' => <<~SOURCE,
    class ItemsController
      def show
        head(valid? ? :ok : 422)
        head(unless found? then :not_found end)
        head(case state; when :ready then 202; else fallback; end)
        finish(:accepted)
      end

      def finish(code)
        render json: payload, status: code
      end
    end
  SOURCE
  'app/jobs/sync_job.rb' => <<~SOURCE
    class SyncJob
      def perform
        result = fetch_rows
        result
      end
    end
  SOURCE
}

output, error, status = Open3.capture3(RbConfig.ruby, '--disable-gems', scanner, stdin_data: JSON.generate(sources))
abort error unless status.success?
files = output.lines.to_h { |line| JSON.parse(line) }
controller, job = sources.keys.map { |path| files.fetch(path).fetch(0) }
codes = controller.fetch('calls').map { |call| call.fetch('status') }
raise "Unexpected statuses: #{codes.inspect}" unless codes == ['ok', '422', 'not_found', nil, '202', nil, 'accepted']
raise 'Missing response helper' unless controller.fetch('calls').last.fetch('via') == 'finish'

calls = job.fetch('calls').map { |call| call.fetch('method') }
raise "Unexpected implicit calls: #{calls.inspect}" unless calls == ['fetch_rows']

forwarding = File.expand_path('../../src/equivalence/native/forwarding.rb', __dir__)
valid = "def wrap(&)\n  render 'item', &\nend"
sources = [valid, "def invalid; render 'item', &\nend"]
output, error, status = Open3.capture3(RbConfig.ruby, '--disable-gems', forwarding, stdin_data: JSON.generate(sources))
abort error unless status.success?
positions = output.lines.map { |line| JSON.parse(line) }
raise 'Incorrect anonymous block locations' unless positions == [[valid.rindex('&')], []]

puts "Ruby #{RUBY_VERSION} parsed conditional and forwarded statuses, implicit job calls and forwarded blocks"
