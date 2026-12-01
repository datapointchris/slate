package cli

import (
	"context"
	"errors"
	"fmt"
	"strings"
	"time"

	"github.com/datapointchris/gotermboard"

	"github.com/datapointchris/slate/cli/internal/api"
)

// scoreDaysShown is the days in a slot's score spark, today the last.
const scoreDaysShown = 14

// placedScoresReadEvery paces the score history, which moves only when an upkeep pass finishes.
const placedScoresReadEvery = 5 * time.Minute

// scoreSparkTitle heads the column of score sparks.
var scoreSparkTitle = fmt.Sprintf("SCORE %dD", scoreDaysShown)

// errPlacedScoresUnanswered is an API older than the score history, which answers its path as
// a record it cannot find.
var errPlacedScoresUnanswered = errors.New("this API answers no score history, so it is older than this CLI")

// placedScoreHistory is a read of the placed scores by day, each record's series by its number.
type placedScoreHistory struct {
	read     api.PlacedScoreDays
	byNumber map[int][]*float64
}

// placedScoreSparks reads every open record's placed score by day, for a tab drawing a spark
// beside each slot. Its read runs off the program's goroutine and touches only its source and
// failure.
type placedScoreSparks struct {
	source  *gotermboard.Source[placedScoreHistory]
	failure error
}

func newPlacedScoreSparks(client *api.Client) *placedScoreSparks {
	s := &placedScoreSparks{}
	s.source = gotermboard.NewSource("score history", placedScoresReadEvery, func(ctx context.Context) (placedScoreHistory, string, error) {
		now := time.Now()
		since := time.Date(now.Year(), now.Month(), now.Day()-(scoreDaysShown-1), 0, 0, 0, 0, time.Local)
		read, err := client.GetPlacedScoreDays(ctx, since, issueZone())
		var apiErr *api.APIError
		if errors.As(err, &apiErr) && apiErr.NotFound() {
			err = errPlacedScoresUnanswered
		}
		s.failure = err
		if err != nil {
			return placedScoreHistory{}, "", err
		}
		history := placedScoreHistory{read: read, byNumber: make(map[int][]*float64, len(read.Records))}
		for _, record := range read.Records {
			history.byNumber[record.Number] = record.Scores
		}
		return history, "", nil
	})
	return s
}

// spark is the record's placed score by day as one glyph a day, blank until the read lands and
// on a day it had none.
func (s *placedScoreSparks) spark(number int) gotermboard.Cell {
	return gotermboard.C(scoreSpark(s.source.Value().byNumber[number]), gotermboard.Cyan)
}

// printed is the score history as --json prints it, nil until it lands.
func (s *placedScoreSparks) printed() *api.PlacedScoreDays {
	if s.source.Status().ReadAt.IsZero() {
		return nil
	}
	read := s.source.Value().read
	read.Days, read.Records = listed(read.Days), listed(read.Records)
	return &read
}

// scoreSpark scales a score's days between their lowest and highest, so the shape shows its
// own moves. A score that never moved draws at mid height, and a day with none draws a space.
func scoreSpark(scores []*float64) string {
	low, high, held := 0.0, 0.0, false
	for _, score := range scores {
		if score == nil {
			continue
		}
		if !held || *score < low {
			low = *score
		}
		if !held || *score > high {
			high = *score
		}
		held = true
	}
	glyphs := []rune(sparkGlyphs)
	var spark strings.Builder
	for _, score := range scores {
		switch {
		case score == nil:
			spark.WriteRune(' ')
		case high == low:
			spark.WriteRune(glyphs[len(glyphs)/2])
		default:
			spark.WriteRune(glyphs[int((*score-low)/(high-low)*float64(len(glyphs)-1)+0.5)])
		}
	}
	return spark.String()
}
