# frozen_string_literal: true

# The small parcel pricing policy used by the test app.
class Parcel
  def self.allowed?(count)
    count >= 1 && count < 13
  end

  def self.cost(count)
    (count + 2) * 3
  end
end
