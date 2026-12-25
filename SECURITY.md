# Security

Report a vulnerability privately with GitHub's "Report a vulnerability" button under
the Security tab. Please do not open a public issue.

The server is meant for one person or a trusted team. It listens on loopback unless
`ABOS_TOKEN` is set. Without a token, any program on the machine can use the API. The
token grants everything, including running command line agents. Keys are stored in
plain text in `data/secrets.json` (mode 600). Agent replies and reported tool input
are untrusted text: the UI never renders them as HTML, but an agent with tools can
still be misled by instructions inside them.
