# frozen_string_literal: true

# Observe a job-like operation independently of request or SQL tracing.
DISPATCH_SAMPLE = <<~RUBY
  module BluePrice
    def pick = :blue
  end
  module GreenPrice
    def pick = :green
  end
  class CustomPrice
    def public_send(*) = :custom
    def self.const_get(*) = Integer
  end
  class AliasedPrice
    def redirect(*) = :custom
    alias public_send redirect
  end
  class NormalPrice
    def pick = :normal
    def self.pick = :class_price
  end
  class DerivedPrice < NormalPrice; end
  class DispatchExample
    def to_str = "actual"
    def actual = :ok

    def conversion
      public_send(self)
    end

    def literal
      public_send(:actual)
    end

    def select_price(object)
      object.public_send(:pick)
    end
    def select_type(namespace)
      namespace.const_get(:String)
    end

    define_method(:pick) { |*| :chosen }
    def method_missing(name, *)
      return :fallback if name == :absent
      super
    end

    def respond_to_missing?(name, *)
      name == :absent || super
    end

    def choose(name)
      send(name)
      __send__(:pick)
      public_send(:absent)
      Object.const_get(:String)
      "Integer".constantize
      "String".safe_constantize
    end

    def evaluated_argument
      send(:pick, pick)
    end

    def ambiguous
      public_send(:pick); public_send(:pick)
    end
  end
RUBY

def check_conversion(root, example)
  result, evidence = Equivalence::DispatchTrace.capture(root:) { example.conversion }
  raise 'Changed conversion result' unless result == :ok
  raise 'Credited conversion as target' if evidence[:complete] || evidence[:events].any?
end

def check_receivers(evidence, expected)
  receivers = evidence[:events].map { |event| event[:receiver] }
  raise "Unexpected receivers #{receivers}" unless receivers == expected
end

def check_owners(root, example)
  _, evidence = Equivalence::DispatchTrace.capture(root:) do
    example.select_price(Object.new.extend(BluePrice))
    example.select_price(Object.new.extend(GreenPrice))
  end
  check_receivers(evidence, ['Object (BluePrice)', 'Object (GreenPrice)'])
end

def check_unnamed_owner(root, example, receiver)
  result, evidence = Equivalence::DispatchTrace.capture(root:) do
    example.select_price(NormalPrice.new)
    example.select_price(receiver)
  end
  raise 'Changed override result' unless result == :special
  raise 'Merged unnamed owner' if evidence[:complete] || !evidence[:gaps].include?('unnamed_owner')

  check_receivers(evidence, ['NormalPrice'])
end

def check_price_owners(root, example)
  check_owners(root, example)
  check_class_owners(root, example)
  single = NormalPrice.new
  def single.pick = :special
  check_unnamed_owner(root, example, single)
  mixin = Module.new { def pick = :special }
  check_unnamed_owner(root, example, NormalPrice.new.extend(mixin))
end

def check_class_owners(root, example)
  _, evidence = Equivalence::DispatchTrace.capture(root:) do
    example.select_price(NormalPrice)
    example.select_price(DerivedPrice)
  end
  raise 'Named class method unresolved' unless evidence[:complete]

  expected = ['NormalPrice.singleton_class', 'DerivedPrice.singleton_class (NormalPrice.singleton_class)']
  check_receivers(evidence, expected)
end

def check_modified_source(root, example, path)
  File.write(path, DISPATCH_SAMPLE.sub('public_send(:actual)', 'public_send(:decoy)'))
  result, evidence = Equivalence::DispatchTrace.capture(root:) { example.literal }
  raise 'Changed loaded method' unless result == :ok
  raise 'Credited modified source' if evidence[:complete] || evidence[:events].any?
end

def check_relative_load(root)
  absolute = DispatchExample.new.method(:select_price)
  Dir.chdir(root) { load 'app/selector.rb' }
  # The load directory is no longer the current directory during capture.
  _, evidence = Equivalence::DispatchTrace.capture(root:) do
    absolute.call(Object.new.extend(BluePrice))
    DispatchExample.new.select_price(Object.new.extend(GreenPrice))
  end
  raise 'Relative source was lost' unless evidence[:complete]

  check_receivers(evidence, ['Object (BluePrice)', 'Object (GreenPrice)'])
end

def check_override(root, example, receiver)
  result, evidence = Equivalence::DispatchTrace.capture(root:) do
    example.select_price(Object.new.extend(BluePrice))
    example.select_price(receiver)
  end
  raise 'Changed override result' unless result == :custom
  raise 'Silently omitted override' if evidence[:complete] || !evidence[:gaps].include?('overridden_dispatch')

  check_receivers(evidence, ['Object (BluePrice)'])
end

def check_lookup_override(root, example)
  result, evidence = Equivalence::DispatchTrace.capture(root:) do
    example.select_type(Object)
    example.select_type(CustomPrice)
  end
  raise 'Changed constant result' unless result == Integer
  raise 'Silently omitted lookup override' unless evidence[:gaps].include?('overridden_dispatch')

  check_receivers(evidence, ['Object.singleton_class'])
end

def check_foreign_dispatch(root, example)
  result, evidence = Equivalence::DispatchTrace.capture(root:) do
    example.select_price(Object.new.extend(BluePrice))
    Thread.new { example.select_price(Object.new.extend(GreenPrice)) }.value
  end
  raise 'Changed child result' unless result == :green
  raise 'Lost foreign dispatch' if evidence[:complete] || !evidence[:gaps].include?('cross_thread')

  check_receivers(evidence, ['Object (BluePrice)'])
end

Dir.mktmpdir do |root|
  FileUtils.mkdir_p(File.join(root, 'app'))
  path = File.join(root, 'app', 'selector.rb')
  File.write(path, DISPATCH_SAMPLE)
  load path
  result, evidence = Equivalence::DispatchTrace.capture(root:) { DispatchExample.new.choose(:pick) }
  raise 'Changed dispatch result' unless result == String
  raise "Lost target #{evidence}" unless evidence[:complete]

  targets = evidence[:events].map { |event| event.values_at(:signal, :target) }
  expected = [%w[send pick], %w[define_method pick], %w[__send__ pick], %w[define_method pick],
              %w[public_send method_missing], %w[method_missing method_missing], %w[const_get String],
              %w[constantize Integer], %w[safe_constantize String]]
  raise "Unexpected dynamic targets #{targets}" unless targets == expected

  owners = evidence[:events].map { |event| event[:receiver] }.uniq
  raise 'Lost receiver identity' unless owners == ['DispatchExample', 'Object.singleton_class', 'String']

  _, evidence = Equivalence::DispatchTrace.capture(root:) { DispatchExample.new.ambiguous }
  raise 'Ambiguous line reported as resolved' unless evidence[:gaps].include?('ambiguous')

  _, evidence = Equivalence::DispatchTrace.capture(root:) { DispatchExample.new.evaluated_argument }
  raise 'Argument call used as dispatch' unless evidence[:gaps].include?('ambiguous')

  check_conversion(root, DispatchExample.new)
  check_price_owners(root, DispatchExample.new)
  check_foreign_dispatch(root, DispatchExample.new)
  [CustomPrice, AliasedPrice].each { |klass| check_override(root, DispatchExample.new, klass.new) }
  check_lookup_override(root, DispatchExample.new)
  check_relative_load(root)
  check_modified_source(root, DispatchExample.new, path)
end
