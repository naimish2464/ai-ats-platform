from flask import Flask, request, jsonify, render_template, session, redirect, url_for, Response, send_from_directory,abort
import speech_recognition as sr
from pydub import AudioSegment
import openai
from openai import OpenAI
import json
import traceback
import os, time, random, string
import requests
from flask_socketio import SocketIO, emit
from utils import extract_text_from_pdf, save_resumes_embedding, get_results
from mongo_connection import get_mongo_client
from dotenv import load_dotenv
from markdown_it import MarkdownIt
from mdit_py_plugins.front_matter import front_matter_plugin
from mdit_py_plugins.footnote import footnote_plugin
from IPython.display import Markdown
import textwrap
import jwt
import re

from google.oauth2.service_account import Credentials  # Correct import
from googleapiclient.discovery import build
import os

import google_auth_oauthlib.flow

from flask_jwt_extended import JWTManager, create_access_token, jwt_required, get_jwt_identity
from pymongo import MongoClient
from werkzeug.security import generate_password_hash, check_password_hash
from bson.objectid import ObjectId
from process import update_job_description,update_job_posting, update_process_status,update_getting_resumes_celery
from email_test import send_mail
import base64
import io
import uuid
from PyPDF2 import PdfReader
from celery import Celery
from celery.app.control import Inspect
import logging
from datetime import datetime, timedelta
import google.auth
from google.auth.transport.requests import Request  # Make sure to import Request
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
import pickle
from google.apps import meet_v2
# Load environment variables
load_dotenv()

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s', filename='app.log', filemode='a')

# Example usage of logging
logging.info("Application startup")

# AudioSegment.converter = "ffmpeg.exe"
# AudioSegment.ffmpeg = "ffmpeg.exe"  # Some versions of pydub might require setting this as well
# AudioSegment.ffprobe ="ffprobe.exe"  # ffprobe is part of ffmpeg and might also need to be specified
AudioSegment.converter = "/usr/bin/ffmpeg"
AudioSegment.ffmpeg = "/usr/bin/ffmpeg"
AudioSegment.ffprobe = "/usr/bin/ffprobe"


app = Flask(__name__)
app.config['JWT_SECRET_KEY'] = os.getenv("JWT_SECRET_KEY")
app.secret_key = os.getenv("SECRET_KEY")
app.config['MAX_CONTENT_LENGTH'] = 16 * 1024 * 1024  # 16 MB limit
app.config['REQUEST_TIMEOUT'] = 300  # 5 minutes timeout
jwt_manager = JWTManager(app)

# Google API credentials and scopes
SCOPES = ['https://www.googleapis.com/auth/calendar']  # Scope for Google Calendar

CLIENT_SECRET_FILE = 'credentials.json'
mongo_client = get_mongo_client()
db = mongo_client.get_database('recruiter')
users_collection = db.get_collection('users') if db.get_collection('users') is not None else db.create_collection('users')
text_data_collection = db.get_collection('text_data') if db.get_collection('text_data') is not None else db.create_collection('text_data')
process_collection = db.get_collection('process') if db.get_collection('process') is not None else db.create_collection('process')
jobs_collection = db.get_collection('jobs') if db.get_collection('jobs') is not None else db.create_collection('jobs')
 
selected_collection = db.get_collection('selected_candidates') if db.get_collection('selected_candidates') is not None  else db.create_collection('selected_candidates')
    
   
    

openai_client = openai.Client(api_key=os.getenv("OPENAI_API_KEY"))
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")

def to_markdown(text):
  text = text.replace('•', '  *')
  return Markdown(textwrap.indent(text, '> ', predicate=lambda _: True))

md = (
    MarkdownIt('commonmark' ,{'breaks':True,'html':True})
    .use(front_matter_plugin)
    .use(footnote_plugin)
    .enable('table')
)

# Simulated process status
process_status = {
    "Creating Job description": "not_started",
    "Job posting": "not_started",
    "Getting resumes from portal": "not_started",
    "Matching resumes with job description": "not_started",
    "Sending resumes to your email": "not_started"
}

# Configure Celery
app.config['CELERY_BROKER_URL'] = 'redis://localhost:6379/0'
app.config['CELERY_RESULT_BACKEND'] = 'redis://localhost:6379/0'
print("celery broker url: ", app.config['CELERY_BROKER_URL'])
celery = Celery(app.name, broker=app.config['CELERY_BROKER_URL'])
celery.conf.update(app.config)


# 27/01/2025
def extract_job_info(text):
    try:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-1.5-flash-latest:generateContent?key={GEMINI_API_KEY}"

        # Payload to be sent in the POST request
        payload = {"contents":[{"parts":[{"text":f"""Extract job information from the following text: {text}. Ensure to extract and include the following details but if not, don't include that section, formatted in markdown:

        Job title:Provide the job title                                    
        About the job: Provide the job introduction.
        Who We Are: Offer a brief overview of the company.
        Your New Role: Describe the job role.
        Your Role Accountabilities: List the responsibilities and accountabilities.
        Qualifications & Experience: Detail the required qualifications and experience.
        Hybrid Working: Describe the working conditions.
        How We Get Things Done: Summarize the company's guiding principles.
        Championing Inclusion at [Company]: Include the company's diversity and inclusion statement.
        For inquiries mobile number if available.
        Ensure the output includes:

        Job title, bold and centered in content (if available)
        Complete description with all specified sections
        If any of the sections are not specified in the text, don't include that respective section. The generated job description must contain all the points mentioned above and be presented in proper markdown format. I want to extract minimum text from the text provided."""}]}]}
        
        headers = {
            "Content-Type": "application/json"
        }
        print("==============\n\n")
        # print("payload: ", payload)
        res = requests.post(url, data=json.dumps(payload), headers=headers)
        # print("res: ", res.json())
        all_items = res.json()['candidates'][0]['content']['parts'][0]['text']
        
        return all_items
    except:
        return None

@app.route('/register', methods=['GET','POST'])
def register():
    if request.method == 'GET':
        return render_template('registration.html')
    data = request.get_json()
    username = data.get('username')
    phone = data.get('phone')
    email = data.get('email')
    password = data.get('password')
    print("username: ", username)
    print("phone: ", phone)
    print("email: ", email)
    print("password: ", password)
    if users_collection.find_one({'username': username}):
        return jsonify({'message': 'User already exists'}), 400

    hashed_password = generate_password_hash(password)
    print("hashed_password: ", hashed_password)
    users_collection.insert_one({'username': username, 'phone': phone, 'email': email, 'password': hashed_password})
    print("User registered successfully")
    return jsonify({'message': 'User registered successfully'}), 201

@app.route('/login', methods=['GET','POST'])
def login():
    if request.method == 'GET':
        return render_template('login.html')
    data = request.get_json()
    username = data.get('email')
    password = data.get('password')

    user = users_collection.find_one({'email': username})
    if not user or not check_password_hash(user['password'], password):
        return jsonify({'message': 'Invalid credentials'}), 401
    
    user['_id'] = str(user['_id'])
    session['user'] = user
    access_token = create_access_token(identity=username)

    # Check if any process is in progress
    job = jobs_collection.find_one({'userid': user['_id'], 'process_status': {'$elemMatch': {'$eq': 'in_progress'}}})
    if job:
        return redirect('/process')

    return jsonify({'access_token': access_token}), 200

# @app.route('/forgot_password_template', methods=['GET'])
# def forgot_password():
    

@app.route('/forgot_password', methods=['GET','POST'])
def forgot_password():
    if request.method == 'GET':
        return render_template('forgot_password.html')
    elif request.method == 'POST':
        from email_test import send_email_2
        DOMAIN = "https://www.yourbestrecruiter.ai"
        data = request.get_json()

        email = data['email']
        user = users_collection.find_one({'email': email})
        if not user:
            return jsonify({'message': 'User not found'}), 404
        
        username = user['username']
        exp = datetime.utcnow() + timedelta(hours=1)
        reset_token = jwt.encode({'user_id': email, 'exp': exp}, app.secret_key, algorithm='HS256')
        path = url_for('change_password', token=reset_token)
        reset_link = f"{DOMAIN}{path}"
        send_email_2([email], 'Reset Password link', username , reset_link)

    return jsonify({'message': 'Password reset link sent to email'}), 200

@app.route('/change_password', methods=['POST','GET'])
def change_password():
    if request.method == 'GET':
        token = request.args.get('token', None)
        print("token: ", token)
        if token:
            try:
                decoded_token = jwt.decode(token, app.secret_key, algorithms=['HS256'])
                email = decoded_token.get('user_id')
                print("email: ", email)
                user = users_collection.find_one({'email': email})
                print("user: ", user)
                if user:
                    return render_template('change_password.html', user_id=email)
                else:
                    return jsonify({'message': 'User not found'}), 404
            except jwt_manager.ExpiredSignatureError:
                return 'Token has expired', 401
            except jwt_manager.InvalidTokenError:
                return 'Invalid token', 401
        user_id = session.get('user_id')
        return render_template('change_password.html', user_id=user_id)
    if request.method == 'POST':
        data = request.get_json()
        email = data.get('hidden_email')
        password = data.get('password')
        print("email: ", email)
        print("password: ", password)

        users_collection.update_one({'email': email}, {'$set': {'password': generate_password_hash(password)}})
        return redirect(url_for('login'))
    
@app.route('/terms_of_services', methods=['GET'])
def terms_of_services():
    return render_template('terms_services.html')

@app.route('/privacy_policy', methods=['GET'])
def privacy_policy():
    return render_template('privacy_policy.html')

@app.route('/change_password_template', methods=['POST'])
def change_password_post():
    return render_template('change_password.html')

@app.route('/send_otp', methods=['POST'])
def send_otp():
    data = request.get_json()
    email = data.get('email')
    user = users_collection.find_one({'email': email})
    if not user:
        return jsonify({'message': 'User not found'}), 404

    # Generate a random 6-digit OTP
    otp = ''.join(random.choice(string.digits) for _ in range(6))
    
    
    return jsonify({'message': 'OTP sent to email'}), 200

@app.route('/logout')
def logout():
    session.clear()
    return redirect(url_for('login'))

@app.route('/')
def home():
    if 'user' in session:
        return render_template('index.html')
    else:
        return render_template('home.html')

def create_or_get_job(user_id, job_info):
    # Find the highest job number for this user
    highest_job = jobs_collection.find_one(
        {'userid': user_id},
        sort=[('job_title', -1)]
    )

    if highest_job and 'job_title' in highest_job:
        # Attempt to split the job title and extract the job number
        job_title_parts = highest_job['job_title'].split('_')
        if len(job_title_parts) > 1 and job_title_parts[1].isdigit():
            job_number = int(job_title_parts[1]) + 1
        else:
            job_number = 1  # Default to 1 if the format is unexpected
    else:
        job_number = 1

    existing_job = jobs_collection.find_one({
        'userid': user_id,
        'process_status.Creating Job description': 'not_started'
    })
    
    if job_info:
        match = re.search(r'# \*\*(.*?)\*\*', job_info)
        if match:
            job_title = match.group(1)
            print("Job Title:", job_title)
        else:
            job_title = f'job_{job_number:03d}'

    print("job info is:", job_info)
    # title_match = re.search(r'<div align="center">(.*?)</div>|<center>(.*?)</center>|job title', job_info)
    # if title_match:
    #     job_title = title_match.group(1) if title_match.group(1) else title_match.group(0)
    # else:
    #     job_title = f'job_{job_number:03d}'
    
    print("job_title is:", job_title)
    
    if existing_job:
        updated_job_info = job_info.replace("job_id", f"job_{str(existing_job['_id'])}")
        jobs_collection.update_one(
            {'_id': existing_job['_id']},
            {'$set': {
                'job_info': updated_job_info, 
                'job_title': job_title,
                'job_id': str(existing_job['_id']),
                'edited': False
            }}
        )
        return str(existing_job['_id'])
    else:
        new_job = {
            'userid': user_id,
            'created_at': datetime.utcnow(),
            'job_info': job_info,
            'job_title': job_title,
            'edited': False,
            'process_status': {
                "Creating Job description": "not_started",
                "Job posting": "not_started",
                "Getting resumes from portal": "not_started",
                "Matching resumes with job description": "not_started",
                "Sending resumes to your email": "not_started"
            }
        }
        result = jobs_collection.insert_one(new_job)
        updated_job_info = job_info.replace("job_id", f"job_{str(result.inserted_id)}")
        jobs_collection.update_one(
            {'_id': result.inserted_id},
            {'$set': {'job_info': updated_job_info}}
        )
        return str(result.inserted_id)

@app.route('/audio-to-text', methods=['POST'])
def audio_to_text():
    print("Starting audio-to-text conversion")
    if 'file' not in request.files:
        print("Error: No file part in the request")
        return jsonify({'error': 'No file part'})
    file = request.files['file']
    if file.filename == '':
        print("Error: No selected file")
        return jsonify({'error': 'No selected file'})
    if file:
        print(f"Processing file: {file.filename}")
        # Save the uploaded file temporarily
        temp_filename = 'temp_audio.' + file.filename.split('.')[-1]
        file.save(temp_filename)
        print(f"Temporary file saved: {temp_filename}")

        # Convert the audio to WAV format
        audio = AudioSegment.from_file(temp_filename)
        audio.export("temp_audio.wav", format="wav")
        print("Audio converted to WAV format")

        # Perform speech recognition
        recognizer = sr.Recognizer()
        with sr.AudioFile("temp_audio.wav") as source:
            audio_data = recognizer.record(source)
        print("Audio data recorded")
        
        try:
            text = recognizer.recognize_google(audio_data)
            print("Speech recognition successful")
        except sr.UnknownValueError:
            print("Error: Speech recognition could not understand the audio")
            return jsonify({'error': 'Speech recognition could not understand the audio'})
        except sr.RequestError:
            print("Error: Could not request results from speech recognition service")
            return jsonify({'error': 'Could not request results from speech recognition service'})

        # Clean up temporary files
        os.remove(temp_filename)
        os.remove("temp_audio.wav")
        print("Temporary files cleaned up")

        # Save the extracted text to the database
        text_data_collection.insert_one({'user_id': session['user']['_id'], 'text': text})
        print("Extracted text saved to database")

        # Extract job information
        job_info = extract_job_info(text)
        print("Job information extracted")
        
        # Create or get job ID
        job_id = create_or_get_job(session['user']['_id'], job_info)
        print(f"Job created or retrieved with ID: {job_id}")

        print("Audio-to-text conversion completed successfully")
        return jsonify({'message': 'Audio processed and text saved to database.', 'job_id': job_id})

@app.route('/pdf-to-text', methods=['POST'])
def pdf_to_text():
    print("<><>><><><>  /pdf-to-text callled ")
    try:
        if 'file' not in request.files:
            return jsonify({'error': 'No file part'}), 400
        print("file found")
        file = request.files['file']
        
        if file.filename == '':
            return jsonify({'error': 'No selected file'}), 400
        print("file not empty")
        # Determine file type based on the extension
        file_extension = file.filename.rsplit('.', 1)[1].lower()
        print("file extension: ", file_extension)
        if file_extension not in ['pdf', 'txt']:
            return jsonify({'error': 'Unsupported file type'}), 400
        print("file extension supported")
        if file_extension == 'pdf':
            text = extract_text_from_pdf(file)
        elif file_extension == 'txt':
            text = file.read().decode('utf-8')  # Assuming UTF-8 encoding for text files

        result = text_data_collection.insert_one({'user_id': session['user']['_id'], 'text': text})
        
        job_info = extract_job_info(text)
        job_id = create_or_get_job(session['user']['_id'], job_info)
        return jsonify({'message': 'File processed and text saved to database.', 'job_id': job_id})
    except Exception as e:
        import traceback
        print(f"Error in PDF to text conversion: {str(e)}")
        print(traceback.format_exc())  # This will print the full stack trace
        return jsonify({'error': 'An error occurred during file processing'}), 500

@app.route('/save-resumes-embedding', methods=['GET'])
def save_resumes():
    save_resumes_embedding()
    return jsonify({'message': 'Resumes embedding saved.'})

@app.route('/get-resumes', methods=['GET'])
def get_resumes():
    query = request.args.get('query')
    resumes = get_results(query)

    return resumes

@app.route('/api/gemini/generate', methods=['POST'])
def gemini_generate():
    if not GEMINI_API_KEY:
        return jsonify({'error': 'GEMINI_API_KEY is not configured'}), 500
    url = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"gemini-1.5-flash-latest:generateContent?key={GEMINI_API_KEY}"
    )
    response = requests.post(url, json=request.get_json(), timeout=60)
    return Response(response.content, status=response.status_code, mimetype='application/json')


@app.route('/api/openai/chat', methods=['POST'])
def openai_chat():
    api_key = os.getenv("OPENAI_API_KEY")
    if not api_key:
        return jsonify({'error': 'OPENAI_API_KEY is not configured'}), 500
    response = requests.post(
        "https://api.openai.com/v1/chat/completions",
        json=request.get_json(),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
        timeout=60,
    )
    return Response(response.content, status=response.status_code, mimetype='application/json')


@app.route('/chat', methods=['POST'])
def chat():
    query = request.json['query']
    
    def generate():
        entire_response = ''
        with open('extracted_text.txt', 'r', encoding='utf-8') as file:
            job_info_json = file.read()
        for message in get_results(query, job_info_json):
            yield message

    return Response(generate(), mimetype='text/event-stream')

def get_process_status(job_id):
    job = jobs_collection.find_one({'_id': ObjectId(job_id)})
    if job:
        if 'log_message' in job:
            print("log_message: ", job['log_message'])
            return job['process_status'], job['log_message']
        
        return job['process_status'], None
    return None, None

def reset_process_status(job_id):
    process_status = {
        "Creating Job description": "not_started",
        "Job posting": "not_started",
        "Getting resumes from portal": "not_started",
        "Matching resumes with job description": "not_started",
        "Sending resumes to your email": "not_started"
    }
    jobs_collection.update_one(
        {'_id': ObjectId(job_id)},
        {'$set': {'process_status': process_status}}
    )

@app.route('/process')
def process():
    # Check if 'user' is in session to determine if the user is logged in
    if 'user' not in session:
        return redirect(url_for('login'))
    return render_template('process.html')

@app.route('/get_jobdesc/<job_id>', methods=['GET'])
def get_jobdesc(job_id):
    job = jobs_collection.find_one({'_id': ObjectId(job_id)})
    if job:
        return jsonify({'description': md.render(job['job_info']), 'edited': job['edited']})
    else:
        return jsonify({'error': 'Job description not found'}), 404

@app.route('/update_jobdesc', methods=['POST'])
def update_jobdesc():
    data = request.get_json()
    new_desc = data['text']
    job_id = data.get('job_id')
    
    if not job_id:
        return jsonify({'error': 'Job ID is required'}), 400
    
    result = jobs_collection.update_one(
        {'_id': ObjectId(job_id)},
        {'$set': {'job_info': new_desc, 'edited': True}}
    )
    
    if result.modified_count > 0:
        return jsonify({'message': 'Job description updated successfully.'})
    else:
        return jsonify({'error': 'Job not found or no changes made.'}), 404

@app.route('/re-run-process', methods=['POST'])
def re_run_process():
    data = request.get_json()
    job_id = data.get('job_id')
    end_date = datetime.now() - timedelta(days=1)
    print(f"=== end_date: {end_date}")
    update_getting_resumes_celery.apply_async((job_id,), eta=str(end_date))
    job_data = jobs_collection.find_one({'_id': ObjectId(job_id)})
    return jsonify({'matched_resumes': job_data['matched_resumes']})

@app.route('/clean', methods=['DELETE'])
def clean_all_jobs():
    try:
        # Delete all jobs from the jobs collection
        result = jobs_collection.delete_many({})
        
        # Return the count of deleted jobs
        return jsonify({'message': f'Deleted {result.deleted_count} jobs.'}), 200

    except Exception as e:
        print(f"Error cleaning all jobs: {str(e)}")
        return jsonify({'error': 'An error occurred while cleaning all jobs.'}), 500

@app.route('/start-process', methods=['GET'])
def start_process():
    # Get all jobs from the collection
    all_jobs = jobs_collection.find({})
    
    # Get the list of job IDs that are currently being processed
    active_tasks = []
    active_dict = celery.control.inspect().active()
    if active_dict:
        active_tasks = [task.id for tasks in active_dict.values() for task in tasks]
    
    for job in all_jobs:
        job_id = str(job['_id'])

        process_status = job.get('process_status', {})
        # Check if the job is already completed or in progress
        if any(status == "done" for status in process_status.values()) or job_id in active_tasks:
            print(f"Job {job_id} is already completed or in progress")
            continue
        
        # Update the job with process status
        jobs_collection.update_one(
            {'_id': ObjectId(job_id)},
            {'$set': {
                'process_status': {
                    "Creating Job description": "not_started",
                    "Job posting": "not_started",
                    "Getting resumes from portal": "not_started",
                    "Matching resumes with job description": "not_started",
                    "Sending resumes to your email": "not_started"
                }
            }}
        )
        
        # Start the process as a Celery task
        print(f"====================== \n\n statred")
        try:
            run_process.delay(job_id)
        except Exception as e:
            print(f"Error in run_process: {str(e)}")
            print(traceback.format_exc())

    return jsonify({'message': 'Process started for all unprocessed jobs.'})

@app.route('/get-matched-resumes/<job_id>', methods=['GET'])
def get_matched_resumes(job_id):
    job = jobs_collection.find_one({'_id': ObjectId(job_id)})
    return jsonify({'matched_resumes': job['matched_resumes']})

@celery.task
def run_process(job_id):
    print("method run process called ")
    try:
        update_job_description(job_id)
    except Exception as e:
        import traceback
        print("print traceback \n", traceback.print_exc())
        print(f"Error in update_job_description: {str(e)}")

    try:
        update_job_posting(job_id)
    except Exception as e:
        print(f"Error in update_job_posting: {str(e)}")
        
    

    job = jobs_collection.find_one({'_id': ObjectId(job_id)})
    
    update_process_status(job_id, "Getting resumes from portal", "in_progress", log_message=f"This process will run on {job['end_date'].date()}")
    try:
        if 'end_date' in job:
            update_getting_resumes_celery.apply_async((job_id,), eta=job['end_date'])
    except Exception as e:
        print(f"Error in update_getting_resumes: {str(e)}")

def check_and_queue_in_progress_jobs():
    try:
        # Ensure Celery app is properly initialized
        if not celery or not celery.control:
            print("Celery app is not properly initialized. Skipping task queue check.")
            return

        # Check if Celery worker is running
        try:
            celery.control.ping(timeout=1)
        except TimeoutError:
            print("No Celery workers are currently running. Please start a Celery worker.")
            return

        # Get all active and reserved tasks
        i = Inspect(app=celery)
        active_tasks = i.active() or {}
        reserved_tasks = i.reserved() or {}
        
        # Combine all task IDs
        all_task_ids = set()
        all_task_ids.update([task['id'] for worker_tasks in active_tasks.values() for task in worker_tasks])
        all_task_ids.update([task['id'] for worker_tasks in reserved_tasks.values() for task in worker_tasks])

        print(f"Current active and reserved tasks: {all_task_ids}")

        # Find all jobs with in-progress or not_started status
        in_progress_jobs = jobs_collection.find({
            "$or": [
                { "process_status.Creating Job description": { "$in": ["not_started", "in_progress"] } },
                { "process_status.Job posting": { "$in": ["not_started", "in_progress"] } },
                { "process_status.Getting resumes from portal": { "$in": ["not_started", "in_progress"] } },
                { "process_status.Matching resumes with job description": { "$in": ["not_started", "in_progress"] } },
                { "process_status.Sending resumes to your email": { "$in": ["not_started", "in_progress"] } }
            ]
        });
        for job in in_progress_jobs:
            job_id = str(job['_id'])
            
            # Check if this job is already in the Celery queue or running
            if job_id not in all_task_ids:
                # If not, add it to the Celery queue
                print("============")
                run_process.apply_async((job_id,), task_id=job_id)
                print(f"Added job {job_id} to Celery queue")
            else:
                print(f"Job {job_id} is already in progress or queued")

        print(f"Total jobs checked: {len(list(in_progress_jobs))}")
        print(f"Total tasks in queue after check: {len(all_task_ids)}")

    except Exception as e:
        print(f"An error occurred while checking and queueing jobs: {str(e)}")

@app.route('/status/<job_id>', methods=['GET'])
def get_status(job_id):
    process_status, log_message = get_process_status(job_id)
    if process_status:
        return jsonify({'process_status': process_status, 'log_message': log_message})
    return jsonify({'error': 'Job not found'}), 404

@app.route('/save-text', methods=['POST'])
def save_text():
    print("<><><>      /save-text api called ")
    data = request.get_json()
    
    if 'text' not in data:
        return jsonify({'error': 'No text provided'}), 400

    text = data['text']
    job_info = extract_job_info(text)

    if not job_info:
        print(" <><><> job-Info is Error  ")
        return jsonify({'error': 'Failed to extract job information from text'}), 400
    
    # Create or get job ID
    job_id = create_or_get_job(session['user']['_id'], job_info)
    print(" <><><> PDF processed and text saved to database ")
    return jsonify({'message': 'PDF processed and text saved to database.', 'job_id': job_id})

# @app.route('/upload-file', methods=['POST'])
# def upload_file():
#     if 'file' not in request.files:
#         return jsonify({'error': 'No file part'})
#     file = request.files['file']
#     if file.filename == '':
#         return jsonify({'error': 'No selected file'})
#     if file:
#         file.save(os.path.join('uploads', file.filename))
#         return jsonify({'message': 'File uploaded successfully', 'filename': file.filename})
#     return jsonify({'error': 'File upload failed'})

@app.route('/jobs', methods=['GET'])
def get_jobs():
    if not 'user' in session:
        return jsonify({'error': 'User not authenticated'}), 401
    if '_id' not in session['user']:
        return jsonify({'error': 'User not authenticated'}), 401
    
    current_user = session['user']['_id']
    print(current_user)
    user = users_collection.find_one({'_id': ObjectId(current_user)})
    if not user:
        return jsonify({'error': 'User not found'}), 404

    jobs = jobs_collection.find({'userid': str(user['_id'])})
    job_list = []
    for job in jobs:
        job['_id'] = str(job['_id'])  # Convert ObjectId to string
        job_list.append(job)

    return jsonify(job_list)

@app.route('/all-jobs-progress', methods=['GET'])
def get_all_jobs_progress():
    if 'user' not in session or '_id' not in session['user']:
        return jsonify({'error': 'User not authenticated'}), 401
    
    current_user_id = session['user']['_id']
    if not current_user_id:
        return jsonify({'error': 'Invalid user ID'}), 400

    try:
        user = users_collection.find_one({'_id': ObjectId(current_user_id)})
        if not user:
            return jsonify({'error': 'User not found'}), 404

        jobs = jobs_collection.find({'userid': str(user['_id'])})
        progress_data = {}

        for job in jobs:
            job_id = str(job['_id'])
            process_status, log_message = get_process_status(job_id)
            if process_status:
                steps = list(process_status.values())
                completed_steps = steps.count('done')
                progress = round((completed_steps / len(steps)) * 100)
                progress_data[job_id] = progress

        return jsonify(progress_data)
    except Exception as e:
        return jsonify({'error': 'Invalid user ID format'}), 400

@app.route('/delete-job/<job_id>', methods=['DELETE'])
def delete_job(job_id):
    if 'user' not in session or '_id' not in session['user']:
        return jsonify({'error': 'User not authenticated'}), 401

    current_user_id = session['user']['_id']
    
    try:
        # Check if the job exists and belongs to the current user
        job = jobs_collection.find_one({'_id': ObjectId(job_id), 'userid': str(current_user_id)})
        
        if not job:
            return jsonify({'error': 'Job not found or you do not have permission to delete it'}), 404
        
        # Delete the job from the jobs collection
        result = jobs_collection.delete_one({'_id': ObjectId(job_id)})
        
        if result.deleted_count == 1:
            # Also delete the corresponding job description if it exists
            jobs_collection.delete_one({'_id': ObjectId(job_id)})
            
            return jsonify({'message': 'Job deleted successfully'}), 200
        else:
            return jsonify({'error': 'Failed to delete the job'}), 500
    
    except Exception as e:
        return jsonify({'error': 'Invalid job ID format'}), 400

@app.route('/test', methods=['GET'])
def test():
    return render_template('homepage.html')

@app.route('/candidates', methods=['GET'])
def test2():
    return render_template('candidates.html')

@app.route('/selected_candidates', methods=['GET'])
def get_selected_candidates():
    if 'user' not in session or '_id' not in session['user']:
        return jsonify({'error': 'User not authenticated'}), 401

    current_user_id = session['user']['_id']
    if not current_user_id:
        return jsonify({'error': 'Invalid user ID'}), 400

    try:
        # Fetch all jobs where "Matching resumes with job description" is "done"
        jobs = jobs_collection.find({"process_status.Matching resumes with job description": "done"})
        
        # Prepare job data
        job_data = []
        for job in jobs:
            job_id = str(job['_id'])
            user_id = str(job['userid'])
            job_title = job['job_title']
            
            # Fetch selected candidates for this job
            selected_candidates = selected_collection.find({'job_id': job_id})
            candidates = []
            for candidate in selected_candidates:
                candidates.append({
                    'candidate_name': candidate['candidate_name'],
                    'filename': candidate['filename'],
                    'score': candidate['score'],
                    'email': candidate['email']
                })
            
            job_data.append({
                'user_id': user_id,
                'job_id': job_id,
                'job_title': job_title,
                'selected_candidates': candidates
            })
        
        return jsonify({'jobs': job_data})
    
    except Exception as e:
        print("Error:\n", str(e))
        logging.error(f"Error fetching jobs: {str(e)}")
        return jsonify({'error': 'Error fetching jobs'}), 500
    


@app.route('/save-interview', methods=['POST'])
def save_interview():
    try:
        data = request.json
        filename = f"interview_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
        
        with open(filename, 'w') as f:
            json.dump(data, f, indent=2)
            
        return {'status': 'success'}, 200
    except Exception as e:
        return {'status': 'error', 'message': str(e)}, 500
    
@app.route('/attachments/<job_id>/<filename>')
def serve_file(job_id, filename):
    directory = os.path.join('attachments', f'job_{job_id}')

    if not os.path.exists(directory):
        abort(404) 

    return send_from_directory(directory, filename)



def get_credentials(host_email):

    creds = None
    token_file = f'token_{host_email.replace("@", "_at_")}.pickle'
    
    
    if os.path.exists(token_file):
        with open(token_file, 'rb') as token:
            creds = pickle.load(token)
    
    try:
        if not creds or not creds.valid:
            if creds and creds.expired and creds.refresh_token:
                creds.refresh(Request())
            else:
                flow = InstalledAppFlow.from_client_secrets_file(
                    'static/json/credentials.json', 
                    SCOPES,
                    redirect_uri='urn:ietf:wg:oauth:2.0:oob'
                )
                print(f'\nPlease sign in with the host account ({host_email})')
                auth_url, _ = flow.authorization_url(prompt='consent')
                print('\nPlease visit this URL to authorize this application:')
                print(auth_url)
                print('\nAfter authorization, you will get a code. Enter it below:')
                code = input('Enter the authorization code: ')
                flow.fetch_token(code=code)
                creds = flow.credentials
                
                with open(token_file, 'wb') as token:
                    pickle.dump(creds, token)

    except Exception as e:
        print(f"Authentication error: {str(e)}")
        print("Make sure you:")
        print(f"1. Are signing in with the host account ({host_email})")
        print("2. Have added the host email as a test user in Google Cloud Console")
        print("3. Are accepting the unverified app warning (if shown)")
        return None
        
    return creds

async def create_open_google_meet(creds):
    """Creates an open Google Meet space and returns the meeting URI."""
    try:
        client = meet_v2.SpacesServiceAsyncClient(credentials=creds)

        request = meet_v2.CreateSpaceRequest(
            space={
                "config": {
                    "access_type": meet_v2.SpaceConfig.AccessType.OPEN,
                }
            }
        )

        response = await client.create_space(request=request)
        meeting_uri = response.meeting_uri
        return meeting_uri

    except Exception as e:  # Catch potential errors during Meet creation
        print(f"Error creating Google Meet: {e}")  # Print the error for debugging
        return None  # Return None to indicate failure    

def create_google_meet_event(datetime_str, candidate_email, recruiter_email):
    try:
        creds = get_credentials(recruiter_email)

        if not creds:
            print("Failed to authenticate. Please check the error messages above.")
            return

        # Create Calendar service
        calendar_service = build('calendar', 'v3', credentials=creds)

        # Correct datetime parsing with milliseconds and 'Z'
        try:
            event_start = datetime.strptime(datetime_str, "%Y-%m-%dT%H:%M:%S.%fZ")  # With milliseconds
        except ValueError:
            event_start = datetime.strptime(datetime_str, "%Y-%m-%dT%H:%M:%S")  # Without milliseconds
        event_end = event_start + timedelta(hours=1)

        # Prepare the event details
        event = {
            'summary': 'Interview with Candidate',
            'description': 'Google Meet Interview',
            'start': {
                'dateTime': event_start.isoformat(),
                'timeZone': 'UTC',
            },
            'end': {
                'dateTime': event_end.isoformat(),
                'timeZone': 'UTC',
            },
            'attendees': [
                {'email': candidate_email},
                {'email': recruiter_email},
            ],
            'conferenceData': {
                'createRequest': {
                    'requestId': str(uuid.uuid4()),  # Random ID for the meeting
                    'conferenceSolutionKey': {
                        'type': 'hangoutsMeet',
                    },
                    'status': {
                        'statusCode': 'success',
                    }
                }
            },
        }

        # Create the event and get the Meet link
        event_result = calendar_service.events().insert(
            calendarId='primary',
            body=event,
            conferenceDataVersion=1,
            sendUpdates='all'
        ).execute()
        

        meet_link = event_result['conferenceData']['entryPoints'][0]['uri']
        return meet_link
    except HttpError as error:
        print(f"Error creating Google Meet event: {error}")
        return None

# Route to handle scheduling
@app.route('/schedule_meeting', methods=['POST'])
def schedule_meeting():
    data = request.json
    candidate_email = data.get("candidate_email")
    recruiter_email = data.get("recruiter_email")
    datetime_str = data.get("datetime")

    if not candidate_email or not recruiter_email or not datetime_str:
        return jsonify({"success": False, "error": "Missing data"}), 400

    # Create Google Meet link via Google Calendar API
    google_meet_link = create_google_meet_event(datetime_str, candidate_email, recruiter_email)

    if google_meet_link:
        subject = "Google Meet Interview Scheduled"
        body = f"Your interview has been scheduled for {datetime_str}.\n\nGoogle Meet Link: {google_meet_link}"

        # Send emails
        email_sent_to_candidate = send_mail(candidate_email, subject, body)
        email_sent_to_recruiter = send_mail(recruiter_email, subject, body)

        if email_sent_to_candidate and email_sent_to_recruiter:
            return jsonify({"success": True, "meet_link": google_meet_link})
        else:
            return jsonify({"success": False, "error": "Failed to send emails"}), 500
    else:
        return jsonify({"success": False, "error": "Failed to create Google Meet link"}), 500

if __name__ == '__main__':
    app.run(debug=True, host="0.0.0.0", port=8080)
    # save_text()
    #socketio.run(app, debug=True)