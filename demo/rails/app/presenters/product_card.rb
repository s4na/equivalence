# frozen_string_literal: true

# List pages batch the card data. A detail page already needs the full reviews.
class ProductCard
  def self.list(ids, member)
    products = Product.where(id: ids).preload(:brand, :variants).index_by(&:id)
    counts = Review.where(product_id: ids).group(:product_id).count
    favorites = member ? member.favorites.where(product_id: ids).pluck(:product_id) : []
    ids.map do |id|
      new(products.fetch(id)).summary(favorites.include?(id), counts.fetch(id, 0))
    end
  rescue KeyError
    raise ProductSearch::Unavailable
  end

  def self.details(product, member)
    favorite = member.present? && member.favorites.exists?(product_id: product.id)
    reviews = product.reviews.as_json(only: %i[rating body])
    StoreTrace.observer&.detail
    new(product).summary(favorite, reviews.length).merge(reviews:, related_ids: product.related_ids)
  end

  def initialize(product)
    @product = product
  end

  def summary(favorite, review_count)
    fields = @product.slice(:id, :name, :category, :price, :stock)
    card = fields.merge(
      favorite:, review_count:, brand: @product.brand.name, engraving: @product.engraving_available?,
      variants: @product.variants.as_json(only: %i[size ruling stock])
    )
    StoreTrace.observer&.card(@product, fields.keys, card)
    card
  end
end
