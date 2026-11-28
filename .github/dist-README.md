# payments-registry: built data

`registry.json` is the whole [payments registry](https://github.com/paychacha/payments-registry) as one file: every payment method, every provider and its coverage. A workflow rebuilds it after each change to the data on `main`. Do not edit this branch by hand; changes go to `main` as pull requests.

The fields are described at the top of [`scripts/build.py`](https://github.com/paychacha/payments-registry/blob/main/scripts/build.py).

- Latest: `https://raw.githubusercontent.com/paychacha/payments-registry/dist/registry.json`
- One fixed version: `https://raw.githubusercontent.com/paychacha/payments-registry/<commit of this branch>/registry.json`

A program that depends on the data should use a fixed version and check the file's SHA-256, and treat every value in it as untrusted text: anyone can propose a change to the registry.

The data is under [CC BY 4.0](https://github.com/paychacha/payments-registry/blob/main/LICENSE).
