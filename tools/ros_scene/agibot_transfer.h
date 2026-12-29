/** One immutable response and one staged request per admitted native endpoint. */
#pragma once
#include <uwvm2/imported/ros/scene/platform_agibot_driver.h>
#include <vector>
namespace uwvm2::imported::ros::scene::agibot
{
    class transfer
    {
        std::vector<std::uint8_t> request_,result_;
        std::uint64_t token_{},until_{};
        std::uint32_t total_{};
        bool executed_{},ready_{};
    public:
        template<class Backend>
        bool exchange(endpoint const& e,pages::part const& p,std::span<std::uint8_t> out,std::size_t& size,
                      std::uint64_t now,std::uint64_t deadline,std::size_t limit,Backend& backend)
        {
            if(!limit || limit>max_frame || e.motion || p.total>limit || out.size()<=pages::header)return false;
            if(p.token!=token_)
            {
                if(p.token<=token_ || p.offset || p.action==pages::fetch || (p.action==pages::commit && p.total))return false;
                token_=p.token;until_=deadline;total_=p.total;executed_=ready_=false;
                request_.clear();result_.clear();
            }
            if(now>=until_)return false;
            if(p.action==pages::put)
            {
                if(executed_ || p.total!=total_ || p.offset!=request_.size())return false;
                request_.insert(request_.end(),p.body.begin(),p.body.end());
                pages::write(out,pages::ack,token_,static_cast<std::uint32_t>(request_.size()),total_);
                size=pages::header;return true;
            }
            if(p.action==pages::commit)
            {
                if(executed_ || p.offset || total_!=p.total || request_.size()!=total_ || !valid_payload(e,false,request_))return false;
                executed_=true; // A lost reply can never cause a repeated service effect.
                auto const capacity=e.response?limit:0;
                auto const until=std::min(deadline,until_);
                if constexpr(requires { backend.transact_paged(request_,result_,capacity,until); })
                {
                    if(backend.transact_paged(request_,result_,capacity,until) || result_.size()>capacity)return false;
                }
                else
                {
                    // Other native backends require a fixed writable span.
                    result_.resize(capacity);
                    std::size_t length{};
                    if(backend.transact(request_,result_,length,until) || length>result_.size())return false;
                    result_.resize(length);
                }
                if(!valid_payload(e,true,result_))return false;
                ready_=true; // Only a complete, validated response can be fetched.
                request_.clear();
            }
            else if(p.action!=pages::fetch || !ready_ || p.total!=result_.size() || p.offset>=result_.size())return false;
            auto count=std::min(out.size()-pages::header,result_.size()-p.offset);
            pages::write(out,pages::data,token_,p.offset,static_cast<std::uint32_t>(result_.size()));
            if(count)std::memcpy(out.data()+pages::header,result_.data()+p.offset,count);
            size=pages::header+count;return true;
        }
    };
}
