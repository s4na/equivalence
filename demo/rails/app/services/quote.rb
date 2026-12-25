# frozen_string_literal: true

# All amounts are integer yen. Each discount is rounded before the next step.
class Quote
  def self.calculate(subtotal, tier, coupon)
    member_discount = tier == 'gold' ? subtotal * 5 / 100 : 0
    discounted = subtotal - member_discount
    coupon_discount = coupon == 'SAVE10' ? [discounted / 10, 500].min : 0
    net = discounted - coupon_discount
    StoreTrace.observer&.quote(net)
    tax = net / 10
    shipping = subtotal.zero? || net >= 5000 ? 0 : 500
    { subtotal:, member_discount:, coupon_discount:, tax:, shipping:, total: net + tax + shipping }
  end
end
