from src.test_fixture import DEMO_MOVIES, DEMO_PASSWORD, DEMO_USERS, seed_demo_movies, seed_demo_users


async def load_demo_data(session_factory) -> int:
    async with session_factory() as session:
        await seed_demo_users(session)
        return await seed_demo_movies(session)


async def test_demo_data_is_loaded_once_even_if_the_script_runs_twice(client, session_factory):
    first = await load_demo_data(session_factory)
    second = await load_demo_data(session_factory)

    assert (first, second) == (len(DEMO_MOVIES), 0)
    catalog = await client.get("/movies/", params={"per_page": 100})
    assert catalog.json()["total"] == len(DEMO_MOVIES)

    # genres, stars and directors are shared between movies, not created again for each one
    distinct_stars = {star for movie in DEMO_MOVIES for star in movie["stars"]}
    stars = await client.get("/stars/", params={"per_page": 100})
    assert stars.json()["total"] == len(distinct_stars)


async def test_every_demo_account_can_log_in(client, session_factory):
    await load_demo_data(session_factory)

    for email in DEMO_USERS:
        r = await client.post("/accounts/login/", json={"email": email, "password": DEMO_PASSWORD})
        assert r.status_code == 200, email


async def test_the_demo_catalog_shows_the_catalog_features(client, session_factory):
    await load_demo_data(session_factory)

    def names(response):
        return {item["name"] for item in response.json()["items"]}

    from_1994 = await client.get("/movies/", params={"year": 1994})
    assert names(from_1994) == {"The Shawshank Redemption", "Pulp Fiction", "Forrest Gump"}

    by_actor = await client.get("/movies/", params={"q": "pacino"})
    assert names(by_actor) == {"The Godfather", "Heat"}

    by_director = await client.get("/movies/", params={"q": "nolan"})
    assert names(by_director) == {"The Dark Knight", "Inception"}

    cheapest = await client.get("/movies/", params={"sort_by": "price", "per_page": 1})
    assert names(cheapest) == {"Amélie"}

    genres = {g["name"]: g["movies_count"] for g in (await client.get("/genres/")).json()}
    assert genres["Crime"] == 4 and genres["Animation"] == 1
