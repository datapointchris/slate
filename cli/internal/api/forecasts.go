package api

import (
	"context"
	"time"
)

// Forecast is each lane's finishes, as forecast.schema.json describes it.
type Forecast struct {
	GeneratedTS    time.Time       `json:"generated_ts"`
	Zone           string          `json:"zone"`
	Unit           string          `json:"unit"`
	WeeksOfHistory int             `json:"weeks_of_history"`
	Runs           int             `json:"runs"`
	HorizonWeeks   int             `json:"horizon_weeks"`
	Lanes          []LaneForecast  `json:"lanes"`
	By             *string         `json:"by"`
	Groups         []ForecastGroup `json:"groups"`
}

// LaneForecast is one lane's weekly history, its rates, and each slot's
// finish. Note says why no slot has a date, where none has.
type LaneForecast struct {
	Lane             string         `json:"lane"`
	WeeksOfCloses    int            `json:"weeks_of_closes"`
	TooLittleHistory bool           `json:"too_little_history"`
	ClosedPerWeek    *float64       `json:"closed_per_week"`
	ArrivingPerWeek  *float64       `json:"arriving_per_week"`
	NoFinish         bool           `json:"no_finish"`
	Note             *string        `json:"note"`
	Weeks            []WeekOfFlow   `json:"weeks"`
	Slots            []SlotForecast `json:"slots"`
}

// WeekOfFlow is one whole week's cost closed and cost filed into a lane.
type WeekOfFlow struct {
	WeekStart string  `json:"week_start"`
	Closed    float64 `json:"closed"`
	Arrived   float64 `json:"arrived"`
}

// SlotForecast is one slot of a lane in the order. A date is a day, which
// stays a string, and null past the horizon or with no forecast.
type SlotForecast struct {
	Position   int     `json:"position"`
	Number     int     `json:"number"`
	Kind       string  `json:"kind"`
	Title      string  `json:"title"`
	CostLeft   float64 `json:"cost_left"`
	CostBasis  string  `json:"cost_basis"`
	CostAhead  float64 `json:"cost_ahead"`
	P50Weeks   *int    `json:"p50_weeks"`
	P85Weeks   *int    `json:"p85_weeks"`
	P50Date    *string `json:"p50_date"`
	P85Date    *string `json:"p85_date"`
	Undated    *string `json:"undated"`
	Initiative *int    `json:"initiative"`
	Pursuits   []int   `json:"pursuits"`
}

// ForecastGroup is the slots of one initiative or pursuit, or of none where
// Number is nil. ClosedByWeek is an initiative's alone.
type ForecastGroup struct {
	Number         *int         `json:"number"`
	Title          *string      `json:"title"`
	Status         *string      `json:"status"`
	Slots          []int        `json:"slots"`
	P50Date        *string      `json:"p50_date"`
	P85Date        *string      `json:"p85_date"`
	Undated        *string      `json:"undated"`
	ClosedByWeek   []WeekClosed `json:"closed_by_week"`
	ClosedPerWeek  *float64     `json:"closed_per_week"`
	DaysToComplete *float64     `json:"days_to_complete"`
}

// WeekClosed is one week's cost an initiative closed.
type WeekClosed struct {
	WeekStart string  `json:"week_start"`
	Closed    float64 `json:"closed"`
}

// ForecastLanes is what --lane accepts, and ForecastGroupings what --by accepts.
var (
	ForecastLanes     = []string{"initiative", "free"}
	ForecastGroupings = []string{"initiative", "pursuit"}
)

// ForecastFilter narrows the forecast to one lane and groups its slots. An
// empty field is left off the query.
type ForecastFilter struct {
	Lane string
	By   string
}

// GetForecast reads each lane's finishes, with dates in zone.
func (c *Client) GetForecast(ctx context.Context, filter ForecastFilter, zone DayZone) (Forecast, error) {
	query := zoneQuery(zone)
	if filter.Lane != "" {
		query.Set("lane", filter.Lane)
	}
	if filter.By != "" {
		query.Set("by", filter.By)
	}
	var forecast Forecast
	err := c.get(ctx, withQuery("/forecasts", query), &forecast)
	return forecast, err
}
