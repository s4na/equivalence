# frozen_string_literal: true

# Diagnostics for application calls on the traced request thread.
module InputObservations
  def application_source(path)
    file = path&.delete_prefix(@root)
    file if file&.start_with?('app/', 'lib/') && file.end_with?('.rb')
  end

  def raised(trace)
    file = application_source(trace.path)
    return unless file

    type = Kernel.instance_method(:class).bind_call(trace.raised_exception)
    name = Module.instance_method(:name).bind_call(type)
    emit('raise', name.to_s, {}, { file: file, line: trace.lineno, method: trace.method_id })
  end

  # Typed diagnostics are independent of identity-based graph edges. A
  # conversion need not originate from any of the observed parameter reads.
  def observe(entry)
    if @observations.length < 50_000
      @observations << entry
    else
      @partial = true
    end
  end

  def scalar(value, token = nil)
    case value
    when nil then 'nil'
    when true then 'b:true'
    when false then 'b:false'
    when Integer then stamp(value)
    when String then token || stamp(String.new(value))
    end
  end

  # A C return gives the call site. Ruby implements NilClass#to_i in
  # an internal Ruby file on some versions, so inspect its direct caller.
  def conversion_site(trace)
    return trace.path if trace.event == :c_return
    return unless trace.defined_class == NilClass && trace.path.start_with?('<internal:')

    frames = caller_locations(1, 8)
    index = frames.index { |frame| frame.base_label == 'to_i' }
    frames[index + 1]&.path if index
  end

  def integer_conversion(trace)
    return unless [String, NilClass].include?(trace.defined_class) && application_source(conversion_site(trace))

    result = trace.return_value
    observe(op: 'to_i', input: scalar(trace.self), value: result && scalar(result), error: result ? nil : 'raised')
  end
end
