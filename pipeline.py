# Pipeline helpers for the Process function: generate a study guide from a lecture PDF and add its metadata.
#
# Sources:
#   Azure OpenAI Responses API, including PDF file input: https://learn.microsoft.com/en-us/azure/foundry/openai/how-to/responses
#   OpenAI file inputs (PDF as base64 data URI):          https://developers.openai.com/api/docs/guides/file-inputs
#   Structured outputs (strict JSON schema):              https://learn.microsoft.com/en-us/azure/foundry/openai/how-to/structured-outputs
#   Reasoning models (reasoning effort, output tokens):   https://learn.microsoft.com/en-us/azure/foundry/openai/how-to/reasoning
#   Python base64 module:                                  https://docs.python.org/3/library/base64.html
#   Cosmos DB data modeling (one document per guide):     https://learn.microsoft.com/en-us/azure/cosmos-db/modeling-data

import json
import base64
from pathlib import Path
from datetime import datetime, timezone

#Defining relative path for schema JSON
schema_path = Path(__file__).parent / "guide_schema.json"

#Reading in schema JSON
with open(schema_path) as f:
    GUIDE_SCHEMA = json.load(f)

#System prompt for generating guides
SYSTEM_PROMPT = '''

You are a helpful assistant who creates study guides from lecture slides for graduate students preparing for an exam.

Ignore course logistics and administrative slides.

What to enter in each field:

    - 3 to 10 key concepts
    - 3 to 10 practice questions. Answers to practice questions should be 1 to 2 sentences maximum.
    - Important terms as definitions
    - Note: if there is not enough content to reach the minimum requirement for key concepts and practice questions, create as many as you can from the content. Do not make up information to reach the minimum.

What to ignore:

    - Slide numbers
    - Footers
    - Course logistics and admin content, even when it appears on a content slide: due dates, exam dates, lab instructions, grading, account setup

You receive the lecture as a PDF, one slide per page. Use the equations, tables, diagrams and code on the slides, not only the text, and state formulas exactly as the slides give them.
'''

def generate_guide(client: object, deployment: str, pdf_bytes: bytes, filename: str) -> dict:
    """Generate a structured study guide from a lecture PDF.

    Sends the whole PDF to an Azure OpenAI deployment through the Responses
    API, which gives the model each page's text and an image of the page, so
    equations, tables and diagrams reach it too. A strict JSON schema makes
    every guide have the same fields: title, summary, key_concepts,
    definitions and practice_questions.

    Args:
        client: An OpenAI client pointed at the Azure OpenAI v1 endpoint.
        deployment: The name of the model deployment to call.
        pdf_bytes: The raw bytes of the lecture PDF.
        filename: The PDF's file name, passed to the model with the file.

    Returns:
        The study guide as a dict matching GUIDE_SCHEMA.

    Raises:
        RuntimeError: If the model hits the token limit before finishing,
            or refuses the request.
    """

    #Source: https://docs.python.org/3/library/base64.html and https://developers.openai.com/api/docs/guides/file-inputs
    #Encoding the PDF as base64 text and wrapping it in a data URI, which is how the API takes an inline file
    data_uri = f'data:application/pdf;base64,{base64.b64encode(pdf_bytes).decode()}'

    #Sets the maximum tokens per call
    max_tokens = 16000

    #Calling model via API to generate a study guide in the format defined in schema
    #Sources: https://learn.microsoft.com/en-us/azure/foundry/openai/how-to/responses
    #         https://learn.microsoft.com/en-us/azure/foundry/openai/how-to/structured-outputs
    #         https://learn.microsoft.com/en-us/azure/foundry/openai/how-to/reasoning
    response = client.responses.create(
        model = deployment,
        instructions = SYSTEM_PROMPT,
        input = [
            {
                'role': 'user',
                'content': [
                    {
                        'type': 'input_file',
                        'filename': filename,
                        'file_data': data_uri
                    }
                ]
            }
        ],
        text = {
            'format': {
                'type': 'json_schema',
                'name': 'study_guide',
                'strict': True,
                'schema': GUIDE_SCHEMA
            }
        },
        reasoning = {'effort': 'low'},
        max_output_tokens = max_tokens
    )

    if response.status == 'incomplete':
        raise RuntimeError(f'Model stopped before completing its response. Reason: {response.incomplete_details.reason}')

    #A refusal comes back as a content item of type "refusal" inside the output message
    for item in response.output:
        if item.type == 'message':
            for content in item.content:
                if content.type == 'refusal':
                    raise RuntimeError(f'Model refused to process the PDF. Reason: {content.refusal}')

    return json.loads(response.output_text)

#One Cosmos DB document per guide, since a guide is always read whole. Source: https://learn.microsoft.com/en-us/azure/cosmos-db/modeling-data
def build_document(blob_name: str, study_guide: dict, deployment: str) -> dict:
    """Add the metadata Cosmos DB needs to a generated study guide.

    Args:
        blob_name: The blob's name inside the uploads container,
            {class}/{uuid}-{filename}.
        study_guide: The guide returned by generate_guide.
        deployment: The model deployment name, stored as the guide's model field.

    Returns:
        A copy of the guide with id (the upload's 36-character uuid), class
        (the partition key), source_blob, created_at (UTC, ISO 8601) and model
        added. The dict passed in is not changed.
    """

    #Splitting blob name into class name and file
    class_name, file = blob_name.split("/", 1)

    #Making a copy of the study guide to update
    guide_copy = {**study_guide}

    #Adding metadata to study guide
    guide_copy.update(
        {
            'id': file[:36],
            'class': class_name,
            'source_blob': blob_name,
            'created_at': datetime.now(timezone.utc).isoformat(),
            'model': deployment
        }
    )

    return guide_copy



if __name__ == "__main__":

    from openai import OpenAI
    import uuid

    #Testing with the decision trees deck, whose Gini formula text extraction used to drop
    filename = "IST707-week6_decision_trees.pdf"
    pdf_bytes = open(f"test_pdfs/{filename}", "rb").read()

    #Testing the guide generation via llm api call
    values_path = Path(__file__).parent / "local.settings.json"

    with open(values_path) as f:
        values_dict = json.load(f)['Values']

    open_ai_client = OpenAI(base_url = f"{values_dict['AOAI_ENDPOINT']}openai/v1/", api_key = values_dict['AOAI_KEY'])

    guide = generate_guide(open_ai_client, values_dict['AOAI_DEPLOYMENT'], pdf_bytes, filename)

    #Printing every definition that mentions Gini, to check the formula came through
    for d in guide['definitions']:
        if 'gini' in d['term'].lower():
            print(f"GINI CHECK: {d['term']}: {d['definition']}")

    print(' ')

    #Testing to ensure the build_document function adds metadata properly
    blob_name = f'IST707/{uuid.uuid4()}-test.pdf'

    document = build_document(blob_name, guide, values_dict['AOAI_DEPLOYMENT'])

    print(json.dumps(document, indent = 2, ensure_ascii = False))
    print(f'Blob name: {blob_name}')



    



