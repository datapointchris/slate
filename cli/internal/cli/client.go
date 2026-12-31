package cli

import (
	"errors"
	"fmt"
	"net/http"
	"net/url"
	"time"

	"github.com/datapointchris/goclikit"
	"github.com/datapointchris/goclilogin"
	"github.com/spf13/cobra"
	"golang.org/x/oauth2"

	"github.com/datapointchris/slate/cli/internal/api"
	"github.com/datapointchris/slate/cli/internal/config"
	"github.com/datapointchris/slate/cli/internal/transport"
)

// errNeedsLogin is returned by tokenSource when there is no stored token. It is a
// normal state, not a crash, so handleAPIError words it as a login hint and marks
// it a credentialRefused.
var errNeedsLogin = errors.New("not logged in")

// loadDeployment reads where slate is pointed. A config that cannot say is a
// credentialRefused, because a person has to fix it. A server that gave no answer
// while --api was checked is returned as it came.
func loadDeployment(cmd *cobra.Command) (goclilogin.Deployment, error) {
	deployment, err := config.Load(cmd.Context(), apiOverride)
	if err != nil && !noAnswer(err) {
		return deployment, credentialRefused{err}
	}
	return deployment, err
}

// newAPIClient builds an authenticated API client for the running command. The
// oauth2 client injects (and refreshes) the bearer token on every request via
// goclilogin's token source, so resource commands never touch tokens directly.
// Each request also carries the trace slate was started under, the caller
// that ran it, and the upkeep pass SLATE_UPKEEP_PASS names. A read revalidates
// the answer kept on disk for it.
//
// Every error after the deployment loads carries it, so handleAPIError words
// a credential failure from what the client was built from.
func newAPIClient(cmd *cobra.Command) (*api.Client, error) {
	return newAPIClientWithin(cmd, apiRequestTimeout)
}

// newTransferClient is newAPIClient for a command whose request carries an artifact version's
// bytes, bounded by artifactTransferTimeout.
func newTransferClient(cmd *cobra.Command) (*api.Client, error) {
	return newAPIClientWithin(cmd, artifactTransferTimeout)
}

func newAPIClientWithin(cmd *cobra.Command, timeout time.Duration) (*api.Client, error) {
	deployment, err := loadDeployment(cmd)
	if err != nil {
		return nil, err
	}
	service := config.IsService()
	carry := func(err error) error { return &builtFrom{deployment: deployment, service: service, err: err} }
	source, err := tokenSource(cmd, deployment)
	if errors.Is(err, errNeedsLogin) {
		return nil, carry(err)
	}
	if err != nil {
		return nil, carry(fmt.Errorf("prepare API client: %w", err))
	}
	// One reusing source serves the bearer header and the answer store's login, so reading the
	// login's subject costs no second token.
	source = oauth2.ReuseTokenSource(nil, source)
	httpClient := oauth2.NewClient(cmd.Context(), source)
	httpClient.Transport = retryingTransport{next: revalidating{
		store: answerStore{dir: config.CachePath("answers"), bound: answerStoreBound},
		login: loginKey(deployment, source),
		next:  namingCaller(carryingUpkeepPass(carryingTrace(cmd, httpClient.Transport))),
	}, pause: randomPause}
	httpClient.Timeout = timeout
	return api.New(deployment.API.Value, httpClient, transport.WrapErrors(carry)), nil
}

// apiRequestTimeout bounds each request, its retries and their pauses included, so an API that
// accepts a connection and never answers fails the command, or a tui read, rather than holding
// it. The slowest read answers in seconds, and goclilogin bounds the token fetch on its own.
// The API's gate sizes its wait, ADMISSION_WAIT_SECONDS in api/connection_admission.py, so each of
// requestAttempts gets its 503 inside this timeout. Its test fails where they stop fitting.
const apiRequestTimeout = 30 * time.Second

// artifactTransferTimeout bounds a request that carries an artifact version's bytes. It gives
// the largest version that the API takes, ARTIFACT_MAX_BYTES in its services/artifacts.py, the
// time to cross a link as slow as transferFloorRate, on top of apiRequestTimeout's answer.
const (
	artifactMaxBytes        = 8 << 20
	transferFloorRate       = 64 << 10
	artifactTransferTimeout = apiRequestTimeout + artifactMaxBytes/transferFloorRate*time.Second
)

// builtFrom is an error from building or using an API client, carrying the
// deployment it was built from and whether it authenticated as a service.
type builtFrom struct {
	deployment goclilogin.Deployment
	service    bool
	err        error
}

func (e *builtFrom) Error() string { return e.err.Error() }

func (e *builtFrom) Unwrap() error { return e.err }

// tokenSource is the config file's token_command where it names one, the
// client-credentials grant for the scopes this run of cmd asks for when
// SLATE_CLIENT_SECRET is set, and otherwise the token this machine logged in for.
//
// A command that declares nothing is refused whoever runs it, so any test
// running it names the omission rather than a service finding it.
func tokenSource(cmd *cobra.Command, d goclilogin.Deployment) (oauth2.TokenSource, error) {
	ctx := cmd.Context()
	grant, declared, err := runGrant(cmd)
	if err != nil {
		return nil, err
	}
	if !declared {
		return nil, fmt.Errorf("%#q declares no service scopes; give its literal Annotations: scopesForService(...) or personOnly()", cmd.CommandPath())
	}
	if d.HandsTokens() {
		return goclilogin.CommandTokenSource(ctx, d.TokenCommand.Argv())
	}
	if config.IsService() {
		return serviceTokenSource(cmd, d, grant)
	}
	login := config.Login(d)
	source, err := goclilogin.TokenSource(ctx, login, goclilogin.NewTokenStore(login))
	if errors.Is(err, goclilogin.ErrNotLoggedIn) {
		return nil, errNeedsLogin
	}
	return source, err
}

// handleAPIError maps an error from a resource command, or from `slate auth token`,
// to its message and its exit status. A missing login, a token refused and a scope
// refused are a credentialRefused, which `exitCodeFor` gives its own status,
// because a person fixes those and nothing about the request was judged. A service
// client is never pointed at a login, because none exists for it. Returns the error
// to return from RunE.
func handleAPIError(err error) error {
	if errors.Is(err, errNeedsLogin) {
		return credentialRefused{errors.New("not logged in — run `slate auth login`")}
	}
	var (
		apiErr *transport.APIError
		built  *builtFrom
	)
	// The API judged the record the write names, so the token is not at fault.
	if errors.As(err, &apiErr) && apiErr.Code == claimedRecordRequired {
		return codedRefusal{apiErr}
	}
	errors.As(err, &built)
	// A handed token's remedy is whatever handed it, so it names the command.
	if built != nil && built.deployment.HandsTokens() {
		d := built.deployment
		var failed *goclilogin.TokenCommandError
		switch {
		case errors.As(err, &failed):
			return credentialRefused{fmt.Errorf("token_command in %s handed no token: %w", d.Path, failed)}
		case errors.As(err, &apiErr) && apiErr.Unauthorized():
			return credentialRefused{fmt.Errorf("%s rejected the token %q handed", d.API.Value, d.TokenCommand)}
		case errors.As(err, &apiErr) && apiErr.Forbidden() && apiErr.Message != "":
			return credentialRefused{fmt.Errorf("the token %q handed: %s", d.TokenCommand, apiErr.Message)}
		}
	}
	// A service has no login to renew, so it is pointed at the scopes it lacks,
	// or else at its id and secret.
	if built != nil && built.service {
		d := built.deployment
		var refused *scopesRefused
		switch {
		case errors.As(err, &refused):
			return credentialRefused{refused}
		case goclilogin.IsSessionRejected(err):
			return credentialRefused{refusedServiceClient(d)}
		case errors.As(err, &apiErr) && apiErr.Unauthorized():
			return credentialRefused{fmt.Errorf("%s rejected the token issued to service client %s", d.API.Value, d.ClientID.Value)}
		case errors.As(err, &apiErr) && apiErr.Forbidden() && apiErr.Message != "":
			return credentialRefused{fmt.Errorf("service client %s: %s", d.ClientID.Value, apiErr.Message)}
		}
	}
	// A refusal at the token endpoint arrives as the transport error of the
	// request that triggered the refresh, so the URL and the raw OAuth error
	// description are what reach the terminal unless they are named here.
	if goclilogin.IsSessionRejected(err) {
		return credentialRefused{errors.New("session expired — run `slate auth login`")}
	}
	if errors.As(err, &apiErr) && apiErr.Unauthorized() {
		return credentialRefused{errors.New("session rejected by the API — run `slate auth login` to re-authenticate")}
	}
	if errors.As(err, &apiErr) && apiErr.StatusCode == http.StatusConflict && apiErr.Message != "" {
		return refusal{apiErr}
	}
	return err
}

// credentialRefused is a login, a token, a scope or the config naming them, which
// the request never got past.
type credentialRefused struct{ error }

func (c credentialRefused) Unwrap() error { return c.error }

// noAnswer is a request the API or the login server never judged: it was never
// sent, its answer was lost, or it answered 429 or 5xx. The same command run later
// can succeed. A write whose outcome is unknown is not one, because running it
// again could do it twice. A transport failure off that list, such as a refused
// certificate, fails the same way every time.
func noAnswer(err error) bool {
	unjudged := func(status int) bool {
		return status == http.StatusTooManyRequests || status >= http.StatusInternalServerError
	}
	var unknown *transport.OutcomeUnknownError
	if errors.As(err, &unknown) {
		return false
	}
	var apiErr *transport.APIError
	if errors.As(err, &apiErr) {
		return unjudged(apiErr.StatusCode)
	}
	// A resource command meets the login server's answer inside its own request's
	// url.Error. `slate auth token` asks for the token directly, so it meets it bare.
	var retrieve *oauth2.RetrieveError
	if errors.As(err, &retrieve) && retrieve.Response != nil && unjudged(retrieve.Response.StatusCode) {
		return true
	}
	var request *url.Error
	return errors.As(err, &request) && (transport.NeverSent(request.Err) || lostInTransport(request.Err))
}

// refusedServiceClient is the provider refusing the service client itself,
// which its id and secret fix rather than any scope.
func refusedServiceClient(d goclilogin.Deployment) error {
	return fmt.Errorf("%s refused service client %s — check client_id in %s, and %s", d.Issuer.Value, d.ClientID.Value, d.Path, config.ClientSecretEnv)
}

// refusal is a 409 the API explained. Its sentence is the whole error, printed
// without the "API request failed (409 Conflict):" prefix APIError adds.
type refusal struct{ *transport.APIError }

func (r refusal) Error() string { return r.Message }

func (r refusal) Unwrap() error { return r.APIError }

// claimedRecordRequired is the code of the API's 403 to a claimed-record
// scope's write on a record whose live claim the write's session does not hold.
const claimedRecordRequired = "claimed_record_required"

// codedRefusal is a refusal of the request that the API coded. It prints the
// code before the API's sentence, so a caller matches the code.
type codedRefusal struct{ *transport.APIError }

func (r codedRefusal) Error() string { return r.Code + ": " + r.Message }

func (r codedRefusal) Unwrap() error { return r.APIError }

// handleArgumentAPIError is handleAPIError for a resource whose arguments the
// API validates, so its 422 is a usage error.
//
// The API refuses an unknown vocabulary value with a 422 naming the values that
// would have worked. Left as a generic failure it exits 1, and a caller that
// retries on 1 and fixes its arguments on 2 retries a typo forever.
func handleArgumentAPIError(err error) error {
	var apiErr *transport.APIError
	if errors.As(err, &apiErr) && apiErr.StatusCode == http.StatusUnprocessableEntity && apiErr.Message != "" {
		return goclikit.UsageError(errors.New(apiErr.Message))
	}
	return handleAPIError(err)
}
