package api

import (
	"context"
)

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
	err := c.Get(ctx, withQuery("/forecasts", query), &forecast)
	return forecast, err
}
