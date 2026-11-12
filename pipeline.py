import io
import json
from pypdf import PdfReader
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

The text is split by "--- Slide N ---" markers and slides may run together in places. Two column slides produce mixed-up text, piece together the intended meaning where text is out of order.
'''

def extract_text(pdf_bytes: bytes) -> str:
    """Extract the text of a lecture PDF, one marked section per slide.

    Args:
        pdf_bytes: The raw bytes of a PDF file.

    Returns:
        The text of every page joined into one string, each page preceded
        by a "--- Slide N ---" marker so the model can tell slides apart.

    Raises:
        ValueError: If no page contains extractable text, which usually
            means the PDF is scanned or image-only.
    """

    #Wrap the bytes in an in-memory file and parse it as a PDF
    pdf_object = PdfReader(io.BytesIO(pdf_bytes))

    pdf_text = []
    extraction_failures = 0

    for slide_number, page_object in enumerate(pdf_object.pages, start = 1):

        #Extract text from each page in PDF
        extracted_text = page_object.extract_text()

        #Checks to see if a page was extracted correctly, if not increases extraction_failures by one
        if len(extracted_text.strip()) == 0:
            extraction_failures += 1

        #Adding a divider between each page (slide) so the model doesn't read it as one long piece of text
        full_text = f"--- Slide {slide_number} --- \n\n {extracted_text} \n\n"

        pdf_text.append(full_text)

    #Joining text from every slide into one string
    text = "".join(pdf_text)

    #If the amount of pages and extraction failures are equal, the PDF had no extractable text. Otherwise return text
    if len(pdf_object.pages) == extraction_failures:
        raise ValueError('The PDF has no extractable text (probably scanned or image-only).')
    else:
        return text

def generate_guide(client: object, deployment: str, slide_text: str) -> dict:
    """Generate a structured study guide from lecture slide text.

    Sends the slide text to an Azure OpenAI deployment with a strict JSON
    schema, so every guide has the same fields: title, summary, key_concepts,
    definitions and practice_questions.

    Args:
        client: An OpenAI client pointed at the Azure OpenAI v1 endpoint.
        deployment: The name of the model deployment to call.
        slide_text: The extracted lecture text, as returned by extract_text.

    Returns:
        The study guide as a dict matching GUIDE_SCHEMA.

    Raises:
        RuntimeError: If the model hits the token limit before finishing,
            or refuses the request.
    """

    #Sets the maximum tokens per call
    max_tokens = 16000

    #Calling model via API to generate a study guide in the format defined in schema
    response = client.chat.completions.create(
        model = deployment,
        messages = [
            {
                'role': 'system',
                'content': SYSTEM_PROMPT
            },
            {
                'role': 'user',
                'content': slide_text
            }
        ],
        response_format = {
            'type': 'json_schema',
            'json_schema': {
                'name': 'study_guide',
                'strict': True,
                'schema': GUIDE_SCHEMA
            }
        },
        reasoning_effort = 'low',
        max_completion_tokens = max_tokens
    )

    if response.choices[0].finish_reason == "length":
        raise RuntimeError('Model hit max token output before it could complete its request.')
    
    if response.choices[0].message.refusal:
        raise RuntimeError(f'Model refused to process the text. Reason: {response.choices[0].message.refusal}')

    return json.loads(response.choices[0].message.content)

def build_document(blob_name: str, study_guide: dict, deployment: str) -> dict:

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

    #Testing function with a real class presentation, displaying first 1,000 words.
    pdf_bytes = open("test_pdfs/IST 707-week9_dimensionality_reduction_pca.pdf", "rb").read()
    text = extract_text(pdf_bytes)

    #print(text[:1000])
    #print(len(text))

    print(' ')

    #Testing schema was read in properly
    #print(GUIDE_SCHEMA['required'])

    print(' ')

    #Testing the guide generation via llm api call
    values_path = Path(__file__).parent / "local.settings.json"

    with open(values_path) as f:
        values_dict = json.load(f)['Values']

    open_ai_client = OpenAI(base_url = f"{values_dict['AOAI_ENDPOINT']}openai/v1/", api_key = values_dict['AOAI_KEY'])

    guide = generate_guide(open_ai_client, values_dict['AOAI_DEPLOYMENT'], text)

    #print(json.dumps(guide, indent = 2))

    print(' ')

    #Testing to ensure the build_document function adds metadata properly
    blob_name = f'IST707/{uuid.uuid4()}-test.pdf'

    document = build_document(blob_name, guide, values_dict['AOAI_DEPLOYMENT'])

    print(json.dumps(document, indent = 2, ensure_ascii = False))
    print(f'Blob name: {blob_name}')



    



