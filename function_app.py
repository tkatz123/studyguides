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

logging.getLogger("azure").setLevel(logging.WARNING)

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

@app.route(route = 'guides', methods = ['GET'])
def list_guides(req: func.HttpRequest) -> func.HttpResponse:
    
    #Retriving information from request
    class_name = req.params.get('class')
    
    #Validate data
    if not class_name:
        return func.HttpResponse(
            'HTTP request is missing class name',
            status_code = 400
        )

    try:
        #Querying cosmos db for all id's, titles, and created_at fields in class_name
        guides = list(guides_container.query_items(query = 'SELECT c.id, c.title, c.created_at FROM c ORDER BY c.created_at DESC', partition_key = class_name))

        return func.HttpResponse(
            json.dumps(guides),
            status_code = 200,
            mimetype = 'application/json'
        )

    except Exception:
        logging.exception("Cosmos DB query to list data in partition failed")
        return func.HttpResponse(
            'Cosmos DB query failed',
            status_code = 500
        )

@app.route(route = 'guides/{id}', methods = ['GET'])
def get_guide(req: func.HttpRequest) -> func.HttpResponse:

    #Getting guide ID from http request
    guide_id = req.route_params.get('id')
    class_name = req.params.get('class')
    
    #Validate data
    if not class_name:
        return func.HttpResponse(
            'HTTP request is missing class name',
            status_code = 400
        )

    try:
        #Retrieve guide by searching for ID within class_name partition
        guide = guides_container.read_item(item = guide_id, partition_key = class_name)
        return func.HttpResponse(
            json.dumps(guide),
            status_code = 200,
            mimetype = 'application/json'
        )

    except ResourceNotFoundError:
        logging.warning("Could not find guide.")
        return func.HttpResponse(
            "Could not find guide",
            status_code = 404
        )

    except Exception:
        logging.exception("Cosmos DB read failed.")
        return func.HttpResponse(
            "Cosmos DB read failed.",
            status_code = 500
        )

@app.route(route = 'guides/{id}', methods = ['DELETE'])
def delete_guide(req: func.HttpRequest) -> func.HttpResponse:

    #Getting guide ID from http request
    guide_id = req.route_params.get('id')
    class_name = req.params.get('class')
    
    #Validate data
    if not class_name:
        return func.HttpResponse(
            'HTTP request is missing class name',
            status_code = 400
        )

    try:
        try:
            #Retrieve guide by searching for ID within class_name partition
            guide = guides_container.read_item(item = guide_id, partition_key = class_name)

        except ResourceNotFoundError:
            logging.warning("Could not find guide.")
            return func.HttpResponse(
                "Could not find guide",
                status_code = 404
            )

        try:

            blob_service.get_blob_client(container = "uploads", blob = guide['source_blob']).delete_blob()

        except ResourceNotFoundError:

            logging.warning("Could not find blob to delete.")        

        #Deleting the guide last, so a failed request can be retried while the guide still records its blob
        guides_container.delete_item(item = guide_id, partition_key = class_name)

        #204: deleted, nothing to return
        return func.HttpResponse(status_code = 204)

    except Exception:
        logging.exception("Deleting guide failed.")
        return func.HttpResponse(
            "Deleting guide failed.",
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

@app.blob_trigger(arg_name = 'myblob', path = 'uploads/{name}', connection = 'STORAGE_CONNECTION', source = 'EventGrid')
def process_upload(myblob: func.InputStream) -> None:

    #Removing prefix from blob name
    blob_name = myblob.name.removeprefix('uploads/')

    #Logging processing start
    logging.info(f'Started processing for {blob_name}')

    try:
        document = process_blob(blob_name)

        #Logging completed processing
        logging.info(f'Processed document. ID: {document['id']}, Title: {document['title']}')

    except ValueError as e:

        logging.exception(f'ValueError occured. {e}')
        return

    except Exception:

        logging.exception("Processing failed")
        raise