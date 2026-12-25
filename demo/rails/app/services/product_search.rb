# frozen_string_literal: true

require 'digest'
require 'net/http'

# OpenSearch determines membership and order. Redis caches only the IDs and total.
class ProductSearch
  class Unavailable < StandardError; end

  CACHE = Redis.new(url: ENV.fetch('REDIS_URL'), timeout: 3)
  ENDPOINT = URI("#{ENV.fetch('SEARCH_URL')}/#{ENV.fetch('DB_NAME')}/_search")

  def initialize(query)
    @body = JSON.generate(query.body)
  end

  def results
    key = "search:#{CatalogState.find(1).published}:#{Digest::SHA256.hexdigest(@body)}"
    cached = CACHE.get(key)
    hits = cached ? JSON.parse(cached) : search
    CACHE.setex(key, 60, JSON.generate(hits)) unless cached

    [hits.fetch('ids'), hits.fetch('total'), cached ? 'HIT' : 'MISS']
  rescue JSON::ParserError, KeyError, SocketError, IOError, SystemCallError, Timeout::Error, Net::HTTPBadResponse
    raise Unavailable
  end

  private

  def request_hits
    timeouts = { open_timeout: 3, read_timeout: 3, write_timeout: 3 }
    response = Net::HTTP.start(ENDPOINT.host, ENDPOINT.port, **timeouts) do |http|
      http.post(ENDPOINT.path, @body, 'Content-Type' => 'application/json')
    end
    raise Unavailable unless response.is_a?(Net::HTTPSuccess)

    data = JSON.parse(response.body)
    raise Unavailable if data['timed_out'] || data.dig('_shards', 'failed') != 0

    data.fetch('hits')
  end

  def search
    hits = request_hits
    ids = hits.fetch('hits').map { |hit| hit.fetch('_source').fetch('id') }
    { 'ids' => ids, 'total' => hits.fetch('total').fetch('value') }
  end
end
