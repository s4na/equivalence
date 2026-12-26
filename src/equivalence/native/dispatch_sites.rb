# frozen_string_literal: true

require 'digest/sha2'

begin
  require 'prism'
rescue LoadError
  # An application bundle may not expose Prism. Never change Gem paths here.
end

module Equivalence
  # Prism identifies lexical sites. Only the VM can supply executed targets.
  class DispatchSites
    NAMES = %i[public_send send __send__ const_get constantize safe_constantize
               define_method define_singleton_method class_eval module_eval instance_eval eval method_missing].freeze
    QUICK = Regexp.union(NAMES.map(&:to_s))

    def initialize(root)
      @root = "#{File.realpath(root)}/"
      @alias = "#{File.expand_path(root)}/"
      @files = {}
      @bytes = 0
    end

    def self.relative?(path)
      path&.end_with?('.rb') && !path.start_with?('/')
    end

    # Use the VM's load-time path, never a guess based on a later Dir.pwd.
    def self.source(path)
      return path unless relative?(path)

      # Skip this helper and the TracePoint callback to reach the event.
      frame = caller_locations(2, 1).first
      return path unless frame && frame.path == path

      frame.absolute_path || path
    end

    def at(path, line)
      return :unknown if DispatchSites.relative?(path)
      return unless path&.start_with?(@root, @alias) && path.end_with?('.rb')

      file = path.delete_prefix(@root).delete_prefix(@alias)
      return unless file.start_with?('app/', 'lib/', 'config/', 'engines/', 'plugins/')

      index = @files[file] ||= parse(@root + file, file)
      index[line]
    end

    private

    def read(path)
      raise 'Untrusted source path' unless File.realpath(path) == path && File.file?(path)
      raise 'Source limit' if @files.length >= 4096

      data = File.binread(path, (4 << 20) + 1)
      @bytes += data.bytesize
      raise 'Source limit' if data.bytesize > 4 << 20 || @bytes > 32 << 20

      data.force_encoding(Encoding::UTF_8)
    end

    def parse(path, file)
      data = read(path)
      return {} unless QUICK.match?(data)
      raise 'Prism unavailable' unless defined?(Prism)

      result = Prism.parse(data)
      raise 'Invalid Ruby' unless result.success?

      index(result.value, file:, source_sha256: Digest::SHA256.hexdigest(data))
    rescue StandardError
      Hash.new(:unknown)
    end

    def signal(node)
      return :method_missing if node.is_a?(Prism::DefNode) && node.name == :method_missing

      node.name if node.is_a?(Prism::CallNode) && NAMES.include?(node.name)
    end

    def each_site(root)
      pending = [root]
      until pending.empty?
        node = pending.pop
        pending.concat(node.compact_child_nodes)
        next unless node.is_a?(Prism::CallNode) || node.is_a?(Prism::DefNode)

        line = ((node.is_a?(Prism::CallNode) && node.message_loc) || node.location).start_line
        yield line, node
      end
    end

    def index(root, **source)
      rows = {}
      calls = Hash.new(0)
      each_site(root) do |line, node|
        calls[line] += 1 if node.is_a?(Prism::CallNode)
        next unless (name = signal(node))

        rows[line] = rows.key?(line) ? :ambiguous : [source.merge(line:, signal: name.to_s), node]
      end
      reject_nested_sends(rows, calls)
    end

    # A second method call on an optimized send line could be the receiver,
    # an argument or a separate expression. Its target is not safe evidence.
    def reject_nested_sends(rows, calls)
      rows.each do |line, entry|
        next unless entry.is_a?(Array) && %w[send __send__].include?(entry.first[:signal])

        rows[line] = :ambiguous if calls[line] != 1 || entry.last.location.end_line != line
      end
    end
  end
end
