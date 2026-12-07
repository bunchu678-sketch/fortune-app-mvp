# Admin Web routing and deployment observation

The admin-only Web build serves pages. The public ingress routes API requests directly to the appropriate backend. Set `FORTUNE_DEPLOYMENT_SURFACE=admin` at build and at runtime. The production build must contain no internal API rewrite for this surface. Other deployment profiles retain their existing rewrite.

Use the pinned dependencies in `fortune-next-app/pnpm-lock.yaml`. Run a frozen install, the TypeScript check, and the production build. Verify that the admin pages render, the ingress returns the expected anonymous API denial, and the Web server returns 404 for direct API requests.

Capture PID, invocation ID, monotonic process start time and the restart counter at the first healthy observation. Repeat the check during deployment. A historical restart count is acceptable if the process identity and counter stay stable. Run `python research/admin_web_observation_20261206.py` to check the regression cases.
