# frozen_string_literal: true

# Validate identifiers before Active Record can coerce malformed values.
class ApplicationController < ActionController::API
  before_action :load_member

  rescue_from ActiveRecord::ActiveRecordError, Mysql2::Error, Redis::BaseError, ProductSearch::Unavailable do
    render json: { error: 'unavailable' }, status: 503
  end

  private

  def positive_integer(value, max = 2_147_483_647)
    return unless value.is_a?(String) && value.match?(/\A[1-9][0-9]{0,9}\z/)

    number = value.to_i
    number if number <= max
  end

  def load_member
    id = positive_integer(request.get_header('HTTP_X_MEMBER_ID'))
    @member = Member.find_by(id:) if id
    StoreTrace.observer&.member(id, @member)
    render json: { error: 'member' }, status: 401 unless @member
  end

  def load_product
    id = positive_integer(request.path_parameters[:id])
    StoreTrace.observer&.param(:id, id) if id
    @product = Product.find_by(id:) if id
    render json: { error: 'product' }, status: 404 unless @product
  end

  def read_integer(key, max)
    return unless request.media_type == 'application/json'

    data = request.body.read(4097).to_s
    return if data.bytesize > 4096

    body = JSON.parse(data, allow_duplicate_key: true)
    value = body[key] if body.is_a?(Hash)
    value if value.is_a?(Integer) && value.between?(1, max)
  rescue JSON::ParserError
    nil
  end
end
