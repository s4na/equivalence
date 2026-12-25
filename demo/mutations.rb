# frozen_string_literal: true

# Run via stdin in a separate Ruby process. No code in the serving app is patched.
require_relative 'config/environment'

def sample(path)
  session = ActionDispatch::Integration::Session.new(Rails.application)
  session.host! 'localhost'
  if path == '/prices/1'
    session.put(path, params: { price: 600 }, headers: { 'X-Member-Id' => '5' }, as: :json)
  else
    session.get(path, headers: { 'X-Member-Id' => '3' })
  end
  { path:, http: { status: session.response.status, body: JSON.parse(session.response.body) } }
end

# Each variation applies to just one request, including any helper calls.
def changed(target, path, &)
  variation = Module.new(&)
  target.prepend(variation)
  sample(path)
ensure
  variation.remove_method(*variation.instance_methods(false))
end

cases = {}
ranked = '/products?q=notebook&sort=price_asc'
cases[:baseline] = sample(ranked)

# Control: different SQL and method calls, same cards and rank.
cases[:refactor] = changed(ProductCard.singleton_class, ranked) do
  def list(ids, member)
    ids.map do |id|
      details(Product.find(id), member).except(:reviews, :related_ids)
    end
  end
end

# Inject one regression per request.
cases[:order] = changed(ProductCard.singleton_class, ranked) do
  def list(ids, member)
    super(ids.sort, member)
  end
end

cases[:filter] = changed(ProductQuery.singleton_class, '/products?size=A5&ruling=grid&in_stock=1') do
  def new(params, page, per_page)
    super(params.except('in_stock'), page, per_page)
  end
end

cases[:override] = changed(Product, '/products/2') do
  def engraving_available?
    engraving || brand.engraving
  end
end

# Keep the success response, but discard both the price and the revision.
cases[:write] = changed(CatalogState.singleton_class, '/prices/1') do
  def change_price(product, price)
    result = nil
    transaction do
      result = super
      raise ActiveRecord::Rollback
    end
    result
  end
end

puts JSON.generate(cases)
