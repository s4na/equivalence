# frozen_string_literal: true

# Join a search to lazy record loading by the search instance and record identity.
module ResultEvents
  def template(trace)
    return emit('template', 'view') if trace.event == :call

    body = trace.return_value
    emit('rendered', 'view')
    @views << [@events.last, body.b] if body.is_a?(String) && body.bytesize >= 32 && @views.size < 300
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
    vars = snapshot(trace)
    vars['$query'] = stamp(@searches&.last)
    emit('search', trace.method_id.to_s, vars, fingerprint: digest(fields))
  end

  def search_scope(trace)
    @searches ||= []
    if trace.event == :call
      @searches << trace.self
      emit('search_start', 'execute', { 'query' => stamp(trace.self) })
    else
      @searches.pop
    end
  end

  def hydration(trace)
    @hydrating ||= []
    if trace.event == :call
      @hydrating << trace.self
    else
      @hydrating.pop
    end
  end

  def relation(trace)
    return if @hydrating.nil? || @hydrating.empty?

    if trace.event == :call
      emit('relation', 'exec_queries', { 'query' => stamp(@hydrating.last) })
    else
      emit('rows', 'exec_queries', identities(trace.return_value))
    end
  end

  def identities(rows)
    return {} unless rows.is_a?(Array)

    rows.each_with_index.to_h { |row, index| [index.to_s, stamp(row)] }
  end

  def results(trace)
    return unless trace.event == :return && trace.return_value.is_a?(Array)

    @collections ||= {}.compare_by_identity
    return if @collections.key?(trace.return_value)

    @collections[trace.return_value] = true
    emit('results', 'results', identities(trace.return_value).merge('query' => stamp(trace.self)))
  end

  def command_name(command)
    return unless command.is_a?(Array) && !command.empty?

    op = command.first.to_s.upcase
    op if op.match?(/\A[A-Z]+\z/) && !%w[AUTH HELLO SELECT].include?(op)
  end

  def redis_result(operation, value)
    return unless %w[GET HGET].include?(operation)

    value.nil? ? 'miss' : 'hit'
  end

  def redis(trace)
    return unless trace.event == :return

    command = parameter(trace)
    op = command_name(command)
    return unless op

    key = stamp(command[1])
    value = stamp(trace.return_value)
    emit('redis', op, { 'key' => key, 'value' => value },
         outcome: redis_result(op, trace.return_value))
  end
end
