from wwft.sources import JobListing, SearchQuery, SourceAdapter


class FakeSource(SourceAdapter):
    name = "fake"
    display_name = "Fake jobs"
    terms_url = "https://fake.example/terms"
    legal_basis = "Test double; no real source is contacted."

    async def search(self, query: SearchQuery) -> list[JobListing]:
        return [
            JobListing(
                source=self.name, source_id=str(n), url=f"https://fake.example/jobs/{n}", title=query.query
            )
            for n in (1, 2)
        ]


class BrokenSource(FakeSource):
    name = "Broken-Source"
    terms_url = "http://fake.example/terms"
    legal_basis = ""

    async def search(self, query: SearchQuery) -> list[JobListing]:
        job = JobListing(source="fake", source_id="1", url="http://fake.example/1", title="x")
        return [job, job]


not_an_adapter = object()
