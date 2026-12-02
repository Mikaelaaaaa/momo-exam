class GatewayModel:
    """The real model behind the LLM Gateway, through an OpenAI-compatible client. Same interface as MockModel:
    alias, calls, tokens, extract(text) and parse_request(text), each returning a list of item dicts."""

    def __init__(self, client, model_name):
        self.client = client
        self.alias = model_name
        self.calls = 0
        self.tokens = 0

    def extract(self, text):
        raise NotImplementedError

    def parse_request(self, text):
        raise NotImplementedError
