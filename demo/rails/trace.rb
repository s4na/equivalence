# frozen_string_literal: true

# Keep application logging off the line-oriented command's output stream.
stream = $stdout
$stdout = $stderr if $PROGRAM_NAME == __FILE__
require_relative 'config/environment'

module StoreTrace
  # Record the binds Rails handed to mysql2, including transactional reads and writes.
  class Observer
    def initialize
      @sql = []
      @params = { member_id: nil }
      @steps = {}
      @links = {}
    end

    def record_sql(event)
      payload = event.payload
      return if payload[:cached] || %w[SCHEMA TRANSACTION].include?(payload[:name])

      args = payload[:type_casted_binds]
      args = args.call if args.respond_to?(:call)
      @sql << { sql: payload.fetch(:sql), args: args || [] }
    end

    def result(response)
      http = { status: response.status, body: JSON.parse(response.body) }
      { http:, sql: @sql, params: @params, steps: @steps, links: response.successful? ? @links : {} }
    end

    def param(name, value)
      @params[name] = value
    end

    def step(name, value)
      @steps[name] = value
    end

    def member(id, record)
      param(:member_id, id)
      step('member.tier', record.tier) if record
    end

    def filters(**values)
      @params.merge!(values)
    end

    def catalog(ids, total, page, per_page)
      @params.merge!(page:, per_page:)
      step('catalog', { ids:, total: })
      step('products', [])
      @links.merge!('items' => %w[catalog.ids products], 'total' => ['catalog.total'],
                    'page' => ['page'], 'per_page' => ['per_page'])
    end

    def detail
      @links['reviews'] = %w[reviews.rating reviews.body]
      @links['related_ids'] = %w[products.category products.id]
    end

    def card(product, fields, values)
      (@steps['products'] ||= []) << values
      (@steps['brands'] ||= {})[product.id.to_s] = product.brand_id
      card_links(product.class.table_name, fields)
    end

    def card_links(table, fields)
      fields.each { |key| @links["product.#{key}"] = ["#{table}.#{key}"] }
      @links['product.brand'] = ['brands.name']
      @links['product.review_count'] = ['reviews.product_id']
      @links['product.favorite'] = @params[:member_id] ? %w[favorites.member_id favorites.product_id] : ['guest']
      @links['product.variants'] = %w[variants.product_id variants.size variants.ruling variants.stock]
    end

    def engraving(id, source)
      @links["product.#{id}.engraving"] = ["#{source.class.table_name}.engraving"]
    end

    def favorite
      @links['favorite'] = %w[method member_id id]
    end

    def cart(rows)
      @steps['cart.rows'] = rows.map { |id, quantity, price| { id:, quantity:, price: } }
      @links['cart.line_total'] = %w[cart_items.quantity products.price]
      @links['subtotal'] = ['cart.line_total']
    end

    def quote(net)
      step('quote.net', net)
      @links['member_discount'] = %w[subtotal members.tier]
      @links['coupon_discount'] = %w[subtotal member_discount coupon]
      @links['quote.net'] = %w[subtotal member_discount coupon_discount]
      @links['shipping'] = %w[quote.net cart.nonempty]
      @links['tax'] = ['quote.net']
      @links['total'] = %w[quote.net tax shipping]
    end

    def prices
      @links['revision'] = ['catalog_state.revision']
      @links['published'] = ['catalog_state.published']
    end

    def price_change(previous)
      step('price.previous', previous)
      @links['price'] = ['price']
      @links['revision'] = %w[catalog_state.revision price.previous price]
    end
  end

  # Observe the actual request bytes and raw hits before the app parses them.
  module SearchCalls
    def post(path, data, ...)
      return super unless path == ProductSearch::ENDPOINT.path

      StoreTrace.observer&.step('search.query', JSON.parse(data))
      super.tap { |response| record_hits(response) if response.is_a?(Net::HTTPSuccess) }
    end

    private

    def record_hits(response)
      hits = JSON.parse(response.body).fetch('hits')
      ids = hits.fetch('hits').map { |hit| hit.fetch('_source').fetch('id') }
      StoreTrace.observer&.step('search.result', { ids:, total: hits.fetch('total').fetch('value') })
    end
  end

  # A fresh comparison can start cold without clearing the server's cache.
  module CacheCalls
    PREFIX = ENV.fetch('TRACE_PREFIX', '')

    def get(key)
      super(PREFIX + key).tap do |cached|
        published = Integer(key.split(':').fetch(1))
        StoreTrace.observer&.step('redis', { published:, outcome: cached ? 'HIT' : 'MISS' })
      end
    end

    def setex(key, ttl, value)
      super(PREFIX + key, ttl, value).tap { StoreTrace.observer&.step('redis.ttl', ttl) }
    end
  end
end

ProductSearch::CACHE.singleton_class.prepend(StoreTrace::CacheCalls)
Net::HTTP.prepend(StoreTrace::SearchCalls)

def trace_headers(input)
  headers = {}
  headers['X-Member-Id'] = input['member'].to_s unless input['member'].nil?
  headers['Content-Type'] = 'application/json' unless input['data'].nil?
  headers
end

def dispatch(input)
  session = ActionDispatch::Integration::Session.new(Rails.application)
  session.host! 'localhost'
  method = input.fetch('method').downcase.to_sym
  session.process(method, input.fetch('path'), headers: trace_headers(input), params: input['data'])
  session.response
end

def capture(input)
  observer = StoreTrace.observer = StoreTrace::Observer.new
  ActiveSupport::Notifications.subscribed(observer.method(:record_sql), 'sql.active_record') do
    observer.result(dispatch(input))
  end
ensure
  StoreTrace.observer = nil
end

if $PROGRAM_NAME == __FILE__
  stream.sync = true
  $stdin.each_line { |line| stream.puts JSON.generate(capture(JSON.parse(line))) }
end
