package spending

// practiceCategories and practiceIncomeCategories translate the practice
// bank's vocabulary: the category its checking account files each payment,
// its salary and its interest under (collectors/practice/bank.py). The
// data is invented, so each value is a verdict on the row, and the reports
// place every one with no model and no network.
//
// The vocabulary is not categorical. Every value the bank writes is here,
// a test in the collector holds the two lists together, and a value of
// one family read on the other family's side is not drift worth counting.
var practiceCategories = map[string]string{
	"Electricity":        "RENT_AND_UTILITIES_GAS_AND_ELECTRICITY",
	"Groceries":          "FOOD_AND_DRINK_GROCERIES",
	"Gym":                "PERSONAL_CARE_GYMS_AND_FITNESS_CENTERS",
	"Insurance":          "GENERAL_SERVICES_INSURANCE",
	"Phone and internet": "RENT_AND_UTILITIES_INTERNET_AND_CABLE",
	"Public transport":   "TRANSPORTATION_PUBLIC_TRANSIT",
	"Rent":               "RENT_AND_UTILITIES_RENT",
	"Restaurants":        "FOOD_AND_DRINK_RESTAURANT",
	"Streaming":          "ENTERTAINMENT_TV_AND_MOVIES",
}

var practiceIncomeCategories = map[string]string{
	"Interest": "INCOME_INTEREST_EARNED",
	"Salary":   "INCOME_SALARY",
}
