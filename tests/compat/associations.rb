# frozen_string_literal: true

# Actual SQLite writes exercise the Rails collection dispatcher outside
# run_callbacks. A rejected add must skip the remaining filters.
class Basket < ActiveRecord::Base
  # A blocked item must never be attached.
  class Item < ActiveRecord::Base
    self.table_name = 'items'
  end

  has_many :items, before_add: [:allowed, ->(basket, _) { basket.log << :before_add }],
                   after_add: :added, before_remove: :removing, after_remove: :removed

  def log = @log ||= []

  def allowed(item)
    log << :allowed
    throw :abort if item.blocked
  end

  def added(_item) = log << :added
  def removing(_item) = log << :removing
  def removed(_item) = log << :removed
end

def capture_callbacks(&)
  (_, callbacks), statements = Equivalence::SQLTrace.capture(enqueues: true) do |sql|
    Equivalence::CallbackTrace.capture(sql, &)
  end
  raise 'Incomplete callback capture' unless callbacks[:complete]

  [callbacks[:events], statements.map { |entry| entry[:sql].split.first.upcase }]
end

Basket.with_connection do |db|
  db.create_table(:baskets)
  db.create_table(:items) do |table|
    table.integer :basket_id
    table.boolean :blocked
  end
end

basket = Basket.create!
item = Basket::Item.create!
events, operations = capture_callbacks do
  basket.items << Basket::Item.new(blocked: true)
  basket.items << item
  raise 'Association add did not persist' unless item.reload.basket_id == basket.id

  basket.items.delete(item)
end
raise 'Association removal did not persist' if item.reload.basket_id
raise 'Unexpected association dispatch' unless basket.log == %i[allowed allowed before_add added removing removed]
raise 'Unexpected association SQL' unless operations == %w[BEGIN UPDATE COMMIT SELECT BEGIN UPDATE COMMIT]

events = events.select { |event| event[:association] == 'items' }
actual = events.map { |event| event.values_at(:target, :chain, :kind, :method, :after_sql) }
expected = [['Basket', 'add', 'before', 'allowed', 0],
            ['Basket', 'add', 'before', 'allowed', 0],
            ['Basket', 'add', 'before', nil, 0],
            ['Basket', 'add', 'after', 'added', 2],
            ['Basket', 'remove', 'before', 'removing', 4],
            ['Basket', 'remove', 'after', 'removed', 6]]
raise "Wrong collection callbacks #{actual.inspect}" unless actual == expected

log = []
events, operations = capture_callbacks do
  Basket.transaction do |outer|
    outer.after_rollback { log << :unexpected }
    Basket.transaction(requires_new: true) do |inner|
      inner.after_commit { log << :committed }
      inner.after_rollback { log << :unexpected }
      Basket.create!
    end
    log << :outer
  end
  Basket.transaction do |tx|
    tx.after_commit { log << :unexpected }
    tx.after_rollback { log << :rolled_back }
    Basket.create!
    raise ActiveRecord::Rollback
  end
  Basket.current_transaction.after_rollback { log << :unexpected }
  Basket.current_transaction.after_commit { log << :immediate }
end
raise 'Unexpected transaction dispatch' unless log == %i[outer committed rolled_back immediate]
raise 'Unexpected transaction SQL' unless operations == %w[BEGIN INSERT COMMIT BEGIN INSERT ROLLBACK]

events = events.select { |event| event[:target] == 'ActiveRecord::Transaction' }
actual = events.map { |event| event.values_at(:chain, :kind, :after_sql) }
expected = [['commit', 'after', 3], ['rollback', 'after', 6], ['commit', 'after', 6]]
raise "Wrong transaction callbacks #{actual.inspect}" unless actual == expected

_, foreign = Equivalence::CallbackTrace.capture do
  Fiber.new { Basket.current_transaction.after_commit { log << :foreign } }.resume
end
raise 'Cross-fiber commit attributed to the caller' if foreign[:complete] || foreign[:events].any?
