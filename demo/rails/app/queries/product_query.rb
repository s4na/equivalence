# frozen_string_literal: true

# The normalized search body also identifies one page in Redis.
class ProductQuery
  SORTS = {
    'id' => [{ id: 'asc' }],
    'price_asc' => [{ price: 'asc' }, { id: 'asc' }],
    'price_desc' => [{ price: 'desc' }, { id: 'asc' }]
  }.freeze

  def initialize(params, page, per_page)
    @term = normalize(params['q'])
    @category = normalize(params['category'])
    @size = normalize(params['size'])
    @ruling = normalize(params['ruling'])
    @in_stock = normalize(params['in_stock']) || '0'
    @sort = normalize(params['sort']) || 'id'
    @offset = (page - 1) * per_page
    @limit = per_page
  end

  def valid?
    return false unless valid_options?

    StoreTrace.observer&.filters(q: @term.to_s, category: @category.to_s, size: @size.to_s, ruling: @ruling.to_s,
                                 in_stock: @in_stock == '1', sort: @sort)
    true
  end

  def body
    {
      query: { bool: clauses }, sort: SORTS.fetch(@sort), from: @offset, size: @limit,
      track_total_hits: true, _source: ['id']
    }
  end

  private

  def valid_options?
    SORTS.key?(@sort) && [nil, 'A5', 'B5'].include?(@size) &&
      [nil, 'grid', 'plain'].include?(@ruling) && %w[0 1].include?(@in_stock)
  end

  def normalize(value)
    # Match Go's strings.TrimSpace, including full-width spaces.
    value.to_s.gsub(/\A[[:space:]]+|[[:space:]]+\z/, '').presence
  end

  def clauses
    filters = []
    filters << { term: { category: @category } } if @category
    variants = variant_filters
    filters << { nested: { path: 'variants', query: { bool: { filter: variants } } } } if variants.any?
    result = { filter: filters }
    result[:must] = { match: { name: { query: @term, operator: 'and' } } } if @term
    result
  end

  # One nested query requires a single variant to match every condition.
  def variant_filters
    filters = []
    filters << { term: { 'variants.size' => @size } } if @size
    filters << { term: { 'variants.ruling' => @ruling } } if @ruling
    filters << { range: { 'variants.stock' => { gt: 0 } } } if @in_stock == '1'
    filters
  end
end
