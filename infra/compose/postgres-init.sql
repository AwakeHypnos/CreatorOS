-- 本地 Compose 使用独立非超级用户运行应用，使 RLS 策略真实生效。
CREATE ROLE creatoros_app LOGIN PASSWORD 'creatoros-app-local' NOSUPERUSER NOCREATEDB NOCREATEROLE;
GRANT CONNECT ON DATABASE creatoros TO creatoros_app;
