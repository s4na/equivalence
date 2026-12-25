# frozen_string_literal: true

# A product can override its brand's engraving policy in either direction.
class Product < ActiveRecord::Base
  belongs_to :brand
  has_many :reviews, -> { order(:id) }
  has_many :variants, -> { order(:id) }

  def engraving_available?
    engraving.nil? ? brand.engraving : engraving
  end

  def related_ids
    Product.where(category:).where.not(id:).order(:id).limit(2).pluck(:id)
  end
end
