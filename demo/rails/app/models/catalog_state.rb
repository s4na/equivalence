# frozen_string_literal: true

# The indexer publishes committed revisions and leaves pending changes visible here.
class CatalogState < ActiveRecord::Base
  self.table_name = 'catalog_state'

  def self.change_price(product, price)
    transaction do
      state = lock.find(1)
      # The product was read before waiting for the lock. Another edit may have won.
      previous = product.reload.price
      StoreTrace.observer&.price_change(previous)
      if previous != price
        product.update!(price:)
        state.update!(revision: state.revision + 1)
      end
      { id: product.id, price:, revision: state.revision }
    end
  end
end
