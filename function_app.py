import azure.functions as func
import logging
import os
import uuid
import json
from azure.storage.blob import BlobServiceClient, ContentSettings
from azure.cosmos import CosmosClient
from azure.core.exceptions import ResourceNotFoundError
from openai import OpenAI
from pipeline import extract_text, generate_guide, build_document

app = func.FunctionApp(http_auth_level=func.AuthLevel.FUNCTION)

blob_service = BlobServiceClient.from_connection_string(os.environ['STORAGE_CONNECTION'])

open_ai_client = OpenAI(base_url = f"{os.environ['AOAI_ENDPOINT']}openai/v1/", api_key = os.environ['AOAI_KEY'])

cosmos_client = CosmosClient.from_connection_string(os.environ['COSMOS_CONNECTION'])
guides_container = cosmos_client.get_database_client('studyguides').get_container_client('guides')

@app.route(route="upload", methods=["POST"])
def upload(req: func.HttpRequest) -> func.HttpResponse:
    logging.info('Python HTTP trigger function processed a request.')

    #Retriving information from request
    class_name = req.params.get('class')
    file_name = req.params.get('filename')
    pdf_bytes = req.get_body()

    #Validate data
    if not class_name or not file_name:
        return func.HttpResponse(
            'HTTP request is missing class name or file name',
            status_code = 400
        )
    elif len(pdf_bytes) == 0 or not pdf_bytes.startswith(b"%PDF"):
        return func.HttpResponse(
            'HTTP request is missing body or is not a PDF',
            status_code = 400
        )
    elif "/" in class_name or "/" in file_name:
        return func.HttpResponse(
            'HTTP request cannot contain a forward slash',
            status_code = 400 
        ) 

    #Creating name for filepath
    name = f"{class_name}/{uuid.uuid4()}-{file_name}"

    #Instanciating blob client
    blob_client = blob_service.get_blob_client(container = "uploads", blob = name)

    #Tries uploading pdf bytes to blob, returns 202 if success and 500 if failed
    try:
        settings = ContentSettings(content_type = "application/pdf")
        blob_client.upload_blob(pdf_bytes, content_settings = settings)
        return func.HttpResponse(
            json.dumps({'blob': name,}),
            status_code = 202,
            mimetype="application/json"
        )
    except Exception:
        logging.exception("Upload failed")
        return func.HttpResponse(
            'Upload failed',
            status_code = 500
        )

def process_blob(blob_name: str) -> dict:

    #Instanciating blob client
    blob_client = blob_service.get_blob_client(container = "uploads", blob = blob_name)

    #Downloading PDF bytes from blob client
    downloaded_bytes = blob_client.download_blob().readall()

    #Extracting text using function from pipeline.py
    text = extract_text(downloaded_bytes)

    #Generating guide using function from pipeline.py with extracted text
    guide = generate_guide(open_ai_client, os.environ['AOAI_DEPLOYMENT'], text)

    #Adding metadata to guide for logging in cosmos with function from pipeline.py
    document = build_document(blob_name, guide, os.environ['AOAI_DEPLOYMENT'])

    #Upserting document to guides container in cosmos
    guides_container.upsert_item(document)

    return document

#This route is temporary used for testing. Will get replaced with an Event Grid trigger
@app.route(route = "process", methods = ["POST"])
def process(req: func.HttpRequest) -> func.HttpResponse:

    blob_name = req.params.get('blob')

    if not blob_name:
        return func.HttpResponse(
            'Blob parameter is missing',
            status_code = 400
        )

    try:
        document = process_blob(blob_name)
        return func.HttpResponse(
            json.dumps({
                'id': document['id'],
                'title': document['title']
            }),
            status_code = 200,
            mimetype = "application/json"
        )
    except ResourceNotFoundError:
        return func.HttpResponse(
            f'No blob with name {blob_name} found.',
            status_code = 404
        )
    except ValueError as e:
        return func.HttpResponse(
            f'Request was well formed but the content can\'t be processed. {e}',
            status_code = 422
        )
    except Exception:
        logging.exception("Processing failed")
        return func.HttpResponse(
            'Processing failed.',
            status_code = 500
        )
