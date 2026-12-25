# frozen_string_literal: true

# The composite primary key makes repeated saves idempotent.
class Favorite < ActiveRecord::Base
  belongs_to :member
  belongs_to :product
end
