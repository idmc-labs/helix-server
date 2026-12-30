# Helix Server

[![Build Status](https://github.com/idmc-labs/helix-server/actions/workflows/test_runner.yml/badge.svg)](https://github.com/idmc-labs/helix-server/actions)
[![Maintainability](https://api.codeclimate.com/v1/badges/2322f4f0041caffe4742/maintainability)](https://codeclimate.com/github/idmc-labs/helix-server/maintainability)
[![Test Coverage](https://api.codeclimate.com/v1/badges/2322f4f0041caffe4742/test_coverage)](https://codeclimate.com/github/idmc-labs/helix-server/test_coverage)

## Initialize environment

Create a `.env` file in the project folder. (For development, blank file is fine)

## Get started with:

```bash
docker compose up
```

## Initialize database

```bash
./init.sh
```

## Initialize database (seed)
```bash
# Fix the full_name constraint
docker compose exec server python manage.py save_users_dummy
docker compose exec server python manage.py create_dummy_users

docker compose exec server python manage.py loadtestdata <case sensitive model_names> --count 2
# eg.
# docker compose exec server python manage.py loadtestdata Country --count 2
# docker compose exec server python manage.py loadtestdata Resource ResourceGroup --count 2
```

And navigate to `localhost:9000/graphiql` to view available graphs.
Use `localhost:9000/graphql` to interact with the server from the client.

## One time commands

### Save geojson for each country

```bash
python manage.py split_geojson
```

### Generate fresh graphql schema.
```bash
python manage.py graphql_schema --out schema.graphql
```

## Populate pre 2016 conflict and disaster data for GIDD
```bash
python manage.py update_pre_2016_gidd_data.py old_conflict_data.csv old_disaster_data.csv
```
### Populate IDPs SADD estimates table
```bash
python manage.py update_idps_sadd_estimates idps_sadd_estimates.csv
```

### Generate the GIDD release revision template
```bash
python manage.py import_gidd_release_revisions --make-template revisions.xlsx
```

### Setup S3 buckets

This will create appropriate buckets with required policies based on the `.env`.

```bash
sh deploy/scripts/s3_bucket_setup.sh
```

### To enable two factor authentication (generate statictoken) of admin user from command line
```bash
python manage.py addstatictoken -t 123456 "admin@idmcdb.org"
```

## Management Command
There are custom management commands available to facilitate specific tasks.

### Populate figure `Calculation Logic`
```bash
./manage.py populate_calculation_logic_field
```
> NOTE: This command populates the `calculation_logic` field in the Figure Table if there is no existing data in it.

### Populate Household Size table and update AHHS data for the year 2024
```bash
./manage.py update_ahhs_2024 update_ahhs.csv
```
> NOTE: This command populates the HouseholdSize Table and updates AHHS data in the Figure Table specifically for the year 2024.

### Force Update GIDD Data
```bash
./manage.py force_update_gidd_data --release-id <id>
```
> NOTE: This command publishes GIDD data for the given release, synchronously. It is refused in the same cases as the `giddUpdateData` mutation: the release does not exist, it is no longer live, its publish window (`GIDD_RELEASE_REPUBLISH_DAYS`, default 7 days) has closed, or another run is in progress.

### Show or hide a GIDD release
```bash
./manage.py set_gidd_release_visibility --release-id <id> --visible --client-id <client-id>
./manage.py set_gidd_release_visibility --release-id <id> --hidden --client-id <client-id>
```
> NOTE: For developers only. Sets `is_visible_in_gidd` on any release, then clears the whole GIDD export cache and warms it again. Use `./manage.py gidd_helper clients` to list the active client ids.

### Refresh the GIDD export cache by hand
```bash
./manage.py gidd_helper clear --yes
./manage.py gidd_helper warmup --internal
```
> NOTE: Saving the live release or its revisions, and publishing data, already do this in the background. A System Admin runs it by hand after correcting a country name or region, which the README revision tables read from the country.

### Testing in development machine
Feel free to test in your style. Here, the ```test-docker-compose.yml``` doesn't persist data from test.
```
docker compose -f docker-compose.yml -f test-docker-compose.yml run --rm server pytest --reuse-db
```
Incase you add additional test with snapshots use below command to regenerate snapshots
```
docker compose -f docker-compose.yml -f test-docker-compose.yml run --rm server pytest --shapshot-update --reuse-db
```
