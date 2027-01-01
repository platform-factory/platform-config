# Public certificates for locking secrets

This folder has one file for each environment that runs Sealed Secrets, named `ENVIRONMENT.pem`. Anyone can use a certificate to lock a secret. Only the matching private key opens it, and that key is never in Git.

To lock a secret with one of these files, see [Give a service a secret](../README.md#give-a-service-a-secret). To add a file, see [Turn it on in an environment](../README.md#turn-it-on-in-an-environment).
