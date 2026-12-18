// Rotate the active token under the shared lock.
void TokenRing::rotate() {
  std::lock_guard guard(mu_);
  active_ = (active_ + 1) % tokens_.size();
}
