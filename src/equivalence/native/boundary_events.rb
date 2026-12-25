# frozen_string_literal: true

# Framework boundary probes share the request's local event stream.
module BoundaryEvents
  WATCH = %i[execute perform_request call with without find render redirect_to head _read_attribute [] to_h
             to_hash].freeze

  def framework(trace)
    return if trace.event == :line || !WATCH.include?(trace.method_id)

    name = trace.defined_class.to_s
    case [name, trace.method_id]
    when ['ActionView::Template', :render] then template(trace)
    when ['ActiveRecord::FinderMethods', :find] then finder(trace)
    else trace.event == :return ? returned(trace, name) : dispatch(trace, name)
    end
  end

  def template(trace)
    return emit('template', 'view') if trace.event == :call

    body = trace.return_value
    emit('rendered', 'view')
    @views << [@events.last, body.b] if body.is_a?(String) && body.bytesize >= 32 && @views.size < 300
  end

  def dispatch(trace, name)
    case trace.method_id
    when :render, :redirect_to, :head
      emit('write', trace.method_id.to_s) if name.start_with?('ActionController::')
    when :execute, :perform_request then search(trace, name)
    when :with, :without
      restriction(trace, name)
    when :call
      emit('cache', 'call', snapshot(trace)) if name.match?(/\ARedis(Client)?(::Client)?\z/)
    end
  end

  def search_client?(name, method)
    (name == 'RSolr::Client' && method == :execute) ||
      (name.start_with?('OpenSearch::') && method == :perform_request)
  end

  def search(trace, name)
    return unless search_client?(name, trace.method_id)

    scope = trace.binding
    fields = %i[request_context body params].filter_map do |key|
      scope.local_variable_get(key) if scope.local_variable_defined?(key)
    end
    emit('search', trace.method_id.to_s, snapshot(trace), fingerprint: digest(fields))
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
    emit('input', trace.binding.local_variable_get(:key).to_s, { 'value' => value })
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
