# frozen_string_literal: true

# Framework boundary probes share the request's local event stream.
module BoundaryEvents
  include ResultEvents

  WATCH = %i[results populate_hits exec_queries execute perform_request call with without find render
             redirect_to head _read_attribute [] to_h to_hash].freeze

  def framework(trace)
    return if trace.event == :line || !WATCH.include?(trace.method_id)

    name = trace.defined_class.to_s
    handler = HANDLERS[[name, trace.method_id]]
    return public_send(handler, trace) if handler

    trace.event == :return ? returned(trace, name) : dispatch(trace, name)
  end

  HANDLERS = {
    ['Sunspot::Search::AbstractSearch', :execute] => :search_scope,
    ['Sunspot::Search::AbstractSearch', :results] => :results,
    ['Sunspot::Search::HitEnumerable', :populate_hits] => :hydration,
    ['ActiveRecord::Relation', :exec_queries] => :relation,
    ['Redis::Client', :call] => :redis,
    ['RedisClient', :call] => :redis,
    ['ActionView::Template', :render] => :template,
    ['ActiveRecord::FinderMethods', :find] => :finder
  }.freeze

  def dispatch(trace, name)
    case trace.method_id
    when :render, :redirect_to, :head
      emit('write', trace.method_id.to_s) if name.start_with?('ActionController::')
    when :execute, :perform_request then search(trace, name)
    when :with, :without
      restriction(trace, name)
    end
  end

  def filter_args(trace)
    scope = trace.binding
    values = scope.local_variables.map { |key| scope.local_variable_get(key) }
    values.flat_map { |item| item.is_a?(Array) ? [item, *item] : [item] }
  end

  def restriction(trace, name)
    return unless name.start_with?('Sunspot::')

    args = filter_args(trace)
    vars = args.each_with_index.to_h { |value, i| [i.to_s, stamp(value)] }
    field = args.find { |value| value.is_a?(Symbol) }
    emit('filter', "#{trace.method_id} #{field}", vars)
  end

  def finder(trace)
    if trace.event == :call
      args = Array(parameter(trace)).each_with_index.to_h { |arg, i| [i.to_s, stamp(arg)] }
      emit('lookup', 'find', args)
    else
      emit('loaded', 'find', { 'record' => stamp(trace.return_value) })
    end
  end

  def parameters(trace, value)
    return input(trace, value) if trace.method_id == :[]
    return unless %i[to_h to_hash].include?(trace.method_id) && trace.return_value.is_a?(Hash)

    trace.return_value.each do |key, array|
      next unless array.is_a?(Array)

      @arrays[array] = true
      emit('input', key.to_s, { 'value' => stamp(array) })
    end
  end

  def input(trace, value)
    @arrays[trace.return_value] = true if trace.return_value.is_a?(Array)
    key = trace.binding.local_variable_get(:key).to_s
    observe(op: 'read', key: key, value: scalar(trace.return_value, value))
    emit('input', key, { 'value' => value })
  end

  def returned(trace, name)
    value = stamp(trace.return_value)
    if name == 'ActionController::Parameters'
      parameters(trace, value)
    elsif trace.method_id == :_read_attribute && name.start_with?('ActiveRecord::')
      emit('attribute', parameter(trace).to_s, { 'owner' => stamp(trace.self), 'value' => value })
    end
  end

  def sql(data)
    return if data[:cached] || data[:name] == 'SCHEMA'

    args = Array(data[:binds]).each_with_index.to_h do |bind, i|
      [i.to_s, stamp(bind.respond_to?(:value_before_type_cast) ? bind.value_before_type_cast : bind)]
    end
    emit('mysql', data[:sql].to_s, args, fingerprint: digest(args))
  end

  def notice(name, _, _, _, data)
    case name
    when 'start_processing.action_controller'
      @pattern = "#{data[:controller]}##{data[:action]}"
    when 'sql.active_record'
      sql(data)
    else
      emit('cache', name, { 'key' => stamp(data[:key]) }, fingerprint: digest(data[:key]))
    end
  rescue StandardError
    @partial = true
  end
end
