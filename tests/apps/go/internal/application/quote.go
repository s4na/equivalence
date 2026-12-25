package application

import "example.invalid/parcel/internal/domain"

func CanShip(units int64) bool {
	return domain.Accepts(units)
}

func Amount(units int64) int64 {
	return domain.Price(units)
}
