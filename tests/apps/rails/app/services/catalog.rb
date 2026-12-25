# frozen_string_literal: true

# Preserve search ranking when fetching titles.
class Catalog
  SQL = 'SELECT title FROM inventory WHERE id = %s AND enabled = 1'

  def initialize(color)
    @color = color
    @key = "catalog:#{color}"
  end

  def fetch
    hit = Boundary.call('cache', ['GET', @key], 'application')
    return finish(hit, 'cache') if hit

    ids = Boundary.call('search', query, 'application', 'cache')
    titles = ids.filter_map { |id| Boundary.call('mysql', [SQL, id], 'search') }
    source = ids.empty? ? 'search' : 'mysql'
    Boundary.call('cache', ['SETEX', @key, 90, titles], 'application', source)
    finish(titles, source)
  end

  private

  def finish(titles, source)
    Boundary.call('application', { titles: titles }, source)
    titles
  end

  def query
    { query: { term: { color: @color } }, sort: [{ rank: 'asc' }], size: 10 }
  end
end
