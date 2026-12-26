# frozen_string_literal: true

# Run only on explicit request, after static analysis, inside a trusted test app.
# Ruby 4.1 may process command-line requires before Bundler's RUBYOPT setup.
require File.expand_path('config/environment', Dir.pwd)
require 'json'

# Resolve ordinary actions and singleton helpers through the loaded Ruby VM.
module RuntimeCheck
  module_function

  def route_matches?(route, verb, path)
    route.verb == verb && route.path.spec.to_s.delete_suffix('(.:format)') == path
  end

  def location(controller, name)
    owner, method = name.split('.', 2)
    target = method ? owner.constantize.method(method) : controller.instance_method(name)
    file, line = target.source_location
    [File.realpath(file), line] if file
  end

  def registration(label)
    verb, path = label.split
    routes = Rails.application.routes.routes.select { |route| route_matches?(route, verb, path) }
    routes.first.defaults if routes.one?
  end

  def resolve(entry)
    defaults = registration(entry.fetch('label'))
    return unless defaults

    controller = "#{defaults.fetch(:controller).camelize}Controller".constantize
    action = entry.fetch('handler')
    controller if defaults[:action] == action && controller.action_methods.include?(action)
  end

  def verify(entry)
    controller = resolve(entry)
    return 'Rails dispatch mismatch' unless controller
    return 'unmodeled action callbacks' if controller._process_action_callbacks.any?

    entry.fetch('definitions').each do |name, expected|
      return 'Ruby method location mismatch' unless location(controller, name) == expected
    end
    nil
  rescue NameError, KeyError, SystemCallError
    'unresolved runtime binding'
  end
end

puts JSON.generate(JSON.parse($stdin.read).map { |entry| RuntimeCheck.verify(entry) })
