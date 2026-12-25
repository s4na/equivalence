package domain

func Accepts(units int64) bool {
	return units > 0 && units < 13
}

func Price(units int64) int64 {
	return units*3 + 6
}
