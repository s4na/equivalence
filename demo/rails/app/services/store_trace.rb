# frozen_string_literal: true

require 'active_support/core_ext/module/attribute_accessors_per_thread'

# Only the local trace driver installs an observer, never the web server.
module StoreTrace
  thread_mattr_accessor :observer
end
