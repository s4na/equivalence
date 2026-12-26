# frozen_string_literal: true

begin
  require 'prism'
rescue LoadError => e
  raise unless e.path == 'prism'

  # Ruby 4.1 ships Prism as a bundled gem. Keep the offline parser on the
  # interpreter's gem path, independent of the inspected application's bundle.
  require 'rubygems'
  Gem.use_paths(Gem.default_dir, [Gem.default_dir])
  require 'prism'
end
