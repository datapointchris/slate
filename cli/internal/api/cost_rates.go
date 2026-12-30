package api

import (
	"context"
	"encoding/json"
	"net/http"
)

// GetCostRates reads every cost rate in force, empty before any push.
func (c *Client) GetCostRates(ctx context.Context) (CostRates, error) {
	var rates CostRates
	err := c.Get(ctx, "/cost-rates", &rates)
	return rates, err
}

// SetCostRates sends a push's body as it was read, so the API checks its shape
// and names each field it refuses. A warning names a moment in zone.
func (c *Client) SetCostRates(ctx context.Context, push json.RawMessage, zone DayZone) (CostRatesWritten, error) {
	var written CostRatesWritten
	err := c.Send(ctx, http.MethodPut, withQuery("/cost-rates", zoneQuery(zone)), push, &written)
	return written, err
}

// GetInitiativeScenarios reads each grouping of an initiative's open issues,
// priced at the cost rates in force, the cheapest first.
func (c *Client) GetInitiativeScenarios(ctx context.Context, ref string) (InitiativeScenarios, error) {
	var scenarios InitiativeScenarios
	err := c.Get(ctx, initiativePath(ref)+"/scenarios", &scenarios)
	return scenarios, err
}
