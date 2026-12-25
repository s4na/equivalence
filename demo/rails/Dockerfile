FROM ruby:4.0.9-slim AS base
WORKDIR /app
ENV BUNDLE_FROZEN=true RAILS_ENV=production
RUN apt-get update && apt-get install -y --no-install-recommends libmariadb3 \
    && rm -rf /var/lib/apt/lists/*

FROM base AS gems
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential default-libmysqlclient-dev libyaml-dev pkg-config
COPY Gemfile Gemfile.lock ./
RUN bundle install --jobs 4

FROM base
COPY --from=gems /usr/local/bundle /usr/local/bundle
COPY Gemfile Gemfile.lock config.ru trace.rb ./
COPY --from=probes active_record.rb /src/equivalence/native/mysql/
COPY app ./app
COPY config ./config
USER nobody
EXPOSE 8080
CMD ["bundle", "exec", "puma", "-b", "tcp://0.0.0.0:8080", "-t", "1:5", "config.ru"]
