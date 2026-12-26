# frozen_string_literal: true

require 'base64'
require 'json'
require 'digest'
require 'rack/mock'
require File.expand_path('config/environment', Dir.pwd) unless defined?(Rails) && Rails.application&.initialized?

require_relative 'input_observations'
require_relative 'result_events'
require_relative 'boundary_events'
require_relative 'rails_trace'

# A single synchronous test request. Object identities never leave this execution.
class RequestTrace
  include BoundaryEvents
  include InputObservations

  FILTER = /\A(sql\.active_record|cache_.*\.active_support|start_processing\.action_controller)\z/

  def initialize
    @root = "#{Rails.root}/"
    @events = []
    @sql_count = 0
    @observations = []
    @partial = false
    @sources = {}
    @views = []
    @arrays = {}.compare_by_identity
  end

  def digest(value)
    Digest::SHA256.hexdigest(JSON.generate(value))
  rescue StandardError
    nil
  end

  def stamp(value)
    case value
    when nil, true, false then ''
    when Integer then "n:#{value}"
    when String then "s:#{Digest::SHA256.hexdigest(value.b)}"
    else "ref:#{value.__id__}"
    end
  end

  def parameter(trace)
    trace.binding.local_variable_get(trace.parameters.first.last)
  end

  def snapshot(trace)
    scope = trace.binding
    vars = scope.local_variables.to_h { |k| [k.to_s, stamp(scope.local_variable_get(k))] }
    Kernel.instance_method(:instance_variables).bind_call(trace.self).each do |k|
      vars[k.to_s] = stamp(Kernel.instance_method(:instance_variable_get).bind_call(trace.self, k))
    end
    vars
  end

  def emit(phase, text, vars = {}, site = {})
    @sql_count += 1 if phase == 'mysql'
    if @events.length < 50_000
      @events << site.merge(phase: phase, text: text, vars: vars)
    else
      @partial = true
    end
  end

  def source(file, line)
    lines = @sources[file] ||= File.readlines(Rails.root.join(file))
    lines.fetch(line - 1, '').strip
  end

  def application(trace, file)
    site = { file: file, line: trace.lineno, self_id: trace.self.__id__, method: trace.method_id }
    vars = snapshot(trace)
    case trace.event
    when :call then emit('enter', trace.method_id.to_s, vars, site)
    when :return then emit('leave', '', vars.merge('$return' => stamp(trace.return_value)), site)
    when :line
      emit('line', source(file, trace.lineno), vars, site)
    end
  end

  TRANSFORMS = %i[map collect compact flatten select filter_map reject sort uniq dup].freeze

  def transformed(trace)
    return unless @arrays.key?(trace.self) && TRANSFORMS.include?(trace.method_id)
    return unless trace.return_value.is_a?(Array)

    @arrays[trace.return_value] = true
    emit('transform', trace.method_id.to_s, { 'before' => stamp(trace.self), 'after' => stamp(trace.return_value) })
  end

  def visit(trace)
    integer_conversion(trace) if trace.method_id == :to_i && %i[c_return return].include?(trace.event)
    return transformed(trace) if trace.event == :c_return
    return raised(trace) if trace.event == :raise

    file = application_source(trace.path)
    file ? application(trace, file) : framework(trace)
  rescue StandardError
    @partial = true
  end

  def request(path)
    trace = TracePoint.new(:call, :return, :line, :c_return, :raise) { |event| visit(event) }
    client = Rack::MockRequest.new(Rails.application)
    trace.enable(target_thread: Thread.current) { client.get(path, 'HTTP_HOST' => 'localhost') }
  end

  def mark_views(body)
    @views.each { |event, fragment| event[:in_body] = body.include?(fragment) }
  end

  def run(path)
    owner = Thread.current
    token = ActiveSupport::Notifications.subscribe(FILTER) do |*args|
      notice(*args) if Thread.current == owner
    end
    response, rails = Equivalence::RailsTrace.capture(-> { @sql_count }) { request(path) }
    mark_views(response.body.b)
    { path: path, **rails, pattern: @pattern, status: response.status, location: response['Location'],
      body: Base64.strict_encode64(response.body), events: @events, observations: @observations, partial: @partial }
  ensure
    ActiveSupport::Notifications.unsubscribe(token) if token
  end
end

requests = JSON.parse(File.read(File.join(__dir__, 'requests.json')))
output = requests.map { |path| RequestTrace.new.run(path) }
File.write(File.join(__dir__, 'events.json'), JSON.generate(output))
