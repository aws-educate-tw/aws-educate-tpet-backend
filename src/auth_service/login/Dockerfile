FROM public.ecr.aws/lambda/python:3.11

COPY auth_service/login/requirements.txt /var/task/
RUN pip install -r /var/task/requirements.txt

COPY auth_service/login/*.py login_rate_limit.py /var/task/
CMD ["lambda_function.lambda_handler"]
