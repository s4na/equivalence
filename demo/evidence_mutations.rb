# frozen_string_literal: true

# Only this test driver loads the overrides. Keep the live servers unchanged.
stream = $stdout
$stdout = $stderr
require_relative 'trace'

# Compare ordinary HTTP results against changed behavior in this driver.
module EvidenceMutations
  # Lock the catalog even though validation will reject the request.
  module EarlyLock
    def update
      CatalogState.transaction { CatalogState.lock.find(1) }
      super
    end
  end

  # Reuse the price read before the lock, skipping the second SELECT.
  module StalePrice
    def update
      @product.define_singleton_method(:reload) { self }
      super
    end
  end

  # Render the ordinary success response and then discard the write.
  module LostFavorite
    def update
      Favorite.transaction do
        super
        raise ActiveRecord::Rollback
      end
    end
  end

  # Both collections have already been read. Keep the original source labels.
  module WrongCount
    def summary(...)
      super.tap { |card| card[:review_count] = @product.variants.length }
    end
  end

  PricesController.prepend(ARGV.first == 'stale' ? StalePrice : EarlyLock)
  FavoritesController.prepend(LostFavorite)
  ProductCard.prepend(WrongCount)
end

stream.sync = true
$stdin.each_line { |line| stream.puts JSON.generate(capture(JSON.parse(line))) }
